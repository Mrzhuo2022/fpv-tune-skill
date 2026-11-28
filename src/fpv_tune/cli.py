"""CLI entry point (thin shell over fpv_tune.api)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import typer

from . import api

app = typer.Typer(
    name="fpv-tune",
    help="FPV 穿越机（Betaflight）分析调参工具：黑盒日志分析 / 智能参数迁移 / 症状诊断，内置安全校验",
    no_args_is_help=True,
    add_completion=False,
)

_CRAFT_KEYS = {
    "size": "frame_size_in", "frame": "frame_size_in",
    "kv": "motor_kv",
    "cells": "battery_cells", "s": "battery_cells",
    "style": "style",
    "prop": "prop_size_in",
    "auw": "auw_g", "weight": "auw_g",
    "fw": "firmware_version",
    "bdshot": "bidirectional_dshot",
    "airframe": "airframe",
}


def _parse_craft(spec: str | None) -> dict | None:
    if not spec:
        return None
    out: dict = {}
    for token in spec.split(","):
        if "=" not in token:
            continue
        key, value = token.split("=", 1)
        key = key.strip().lower()
        if key in _CRAFT_KEYS:
            out[_CRAFT_KEYS[key]] = value.strip()
    return out or None


def _read_text(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    try:
        return Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        _emit({"ok": False, "message": f"读取配置失败：{exc}"}, True)
        raise typer.Exit(2) from exc


def _emit(data: dict, as_json: bool, summary: str | None = None) -> None:
    if summary and not as_json:
        typer.secho(summary, fg=typer.colors.CYAN, bold=True, err=False)
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

@app.command("parse-diff")
def parse_diff(
    file: str = typer.Argument(..., help="diff/dump 文本文件路径，- 表示 stdin"),
    as_json: bool = typer.Option(False, "--json/", help="输出完整 JSON"),
):
    """解析 Betaflight diff/dump：识别固件版本、映射新旧参数名、对比默认值"""
    data = api.parse_diff_api(_read_text(file))
    fw = data["firmware"]["version"]
    summary = (f"固件：{fw}（{data['firmware'].get('target') or '目标未知'}）｜"
               f"解析 {len(data['settings'])} 项设置｜"
               f"{len(data['legacy_names_mapped'])} 个旧参数名已映射｜"
               f"{len(data['differences_vs_default'])} 项偏离默认值")
    _emit(data, as_json, summary)


@app.command("get-profile")
def get_profile(
    craft: str = typer.Option(None, help='机型规格，如 "size=5,kv=1750,cells=6,style=freestyle"'),
    as_json: bool = typer.Option(False, "--json/", help="输出完整 JSON"),
):
    """按机型（尺寸/用途/电机）给出调参起点与理由（新手第一步）"""
    data = api.get_profile_api(_parse_craft(craft))
    notes = "\n".join(f"  - {n}" for n in data.get("notes", []))
    summary = f"{data['summary']}\n注意事项：\n{notes}"
    _emit(data, as_json, summary)


@app.command()
def diagnose(
    description: str = typer.Argument(..., help="大白话故障描述（中/英），可包含多个症状"),
    as_json: bool = typer.Option(False, "--json/", help="输出完整 JSON"),
):
    """根据口语化的故障描述诊断调参问题（如"电机烫""翻滚回弹""大油门抖"）"""
    data = api.diagnose_api(description)
    if data.get("ok"):
        matched = "、".join(m["display_name"] for m in data["matches"])
        causes = "\n".join(f"  {c['confidence']:.0%}  {c['name']}" for c in data["causes"][:4])
        warns = "\n".join(f"  ⚠ {w}" for w in data.get("stop_and_warn", []))
        summary = f"识别症状：{matched}\n可能原因（按可能性排序）：\n{causes}"
        if warns:
            summary += f"\n安全警告：\n{warns}"
        _emit(data, as_json, summary)
    else:
        _emit(data, True)


@app.command("analyze-blackbox")
def analyze_blackbox(
    log: str = typer.Argument(..., help="黑盒日志路径 (.bbl/.bfl/.csv)"),
    as_json: bool = typer.Option(False, "--json/", help="输出完整 JSON"),
):
    """分析黑盒日志：振荡频率/噪声/阶跃过冲/跟踪误差"""
    data = api.analyze_blackbox_api(log)
    if data.get("ok"):
        findings = "\n".join(f"  - {f}" for f in data.get("findings", []))
        _emit(data, as_json, f"{data.get('summary', '')}\n{findings}")
    else:
        _emit(data, True)


@app.command("compare-blackbox")
def compare_blackbox(
    before: str = typer.Argument(..., help="调参前的日志路径"),
    after: str = typer.Argument(..., help="调参后的日志路径"),
    as_json: bool = typer.Option(False, "--json/", help="输出完整 JSON"),
):
    """对比调参前后的两份日志，验证调整是否真的有效（调参闭环）"""
    data = api.compare_blackbox_api(before, after)
    icon = {"improved": "✅ 改善", "regressed": "⛔ 恶化", "mixed": "⚠️ 好坏参半",
            "unchanged": "➖ 无明显变化", "inconclusive": "❓ 无法可靠比较"}.get(data.get("verdict"), "❓")
    findings = "\n".join(f"  - {f}" for f in data.get("findings", []))
    summary = f"对比结论：{icon}\n{findings}\n下一步：{data.get('next_step', '')}"
    _emit(data, as_json, summary)


@app.command()
def recommend(
    craft: str = typer.Option(None, help='机型规格，如 "size=5,style=freestyle,fw=4.5.1"'),
    diff: str = typer.Option(None, help="当前配置 diff 文件路径（提供后按实际值计算）"),
    symptom: str = typer.Option(None, help="故障/感受描述（与 log 可同时提供）"),
    log: str = typer.Option(None, help="黑盒日志路径（与 symptom 可同时提供）"),
    as_json: bool = typer.Option(False, "--json/", help="输出完整 JSON"),
):
    """综合症状 + 黑盒日志 + 当前配置，生成一步安全的调参方案（含回退命令）"""
    data = api.recommend_api(
        craft=_parse_craft(craft),
        diff_text=_read_text(diff) if diff else None,
        symptom_description=symptom,
        log_path=log,
    )
    changes = "\n".join(f"  {c['param']}: {c['from_value']} → {c['to_value']}" for c in data["changes"])
    summary = f"{data['summary']}\n调整：\n{changes or '  （无）'}"
    _emit(data, as_json, summary)


@app.command()
def migrate(
    ref_diff: str = typer.Option(..., help="基准机 diff/dump 文件路径"),
    ref_craft: str = typer.Option(..., help='基准机规格，如 "size=5,kv=1750,cells=6,style=freestyle"'),
    target_craft: str = typer.Option(..., help='目标机规格，如 "size=7,kv=1300,cells=6,style=longrange"'),
    target_diff: str = typer.Option(None, help="目标机当前 diff（可选，作为幅度基线）"),
    as_json: bool = typer.Option(False, "--json/", help="输出完整 JSON"),
):
    """把基准机调校按硬件差异（桨径/重量/KV×电压/用途）缩放迁移到目标机，绝不硬拷贝"""
    data = api.migrate_api(
        reference_diff=_read_text(ref_diff),
        reference_craft=_parse_craft(ref_craft),
        target_craft=_parse_craft(target_craft),
        target_diff_text=_read_text(target_diff) if target_diff else None,
    )
    reasons = "\n".join(f"  - {r}" for r in data.get("scaling_reasons", []))
    summary = f"{data['message']}\n缩放依据：\n{reasons}"
    _emit(data, as_json, summary)


@app.command("check-config")
def check_config(
    diff: str = typer.Option(None, help="配置 diff 文件路径"),
    craft: str = typer.Option(None, help="机型规格（提升前提校验准确度）"),
    as_json: bool = typer.Option(False, "--json/", help="输出完整 JSON"),
):
    """安全校验一份配置：危险值、危险组合、与默认值差异"""
    data = api.check_config_api(diff_text=_read_text(diff) if diff else None,
                                craft=_parse_craft(craft))
    icon = {"safe": "✅ SAFE", "caution": "⚠️  CAUTION", "blocked": "⛔ BLOCKED"}[data["verdict"]]
    findings = "\n".join(f"  [{f['level']}] {f['message']}" for f in data["findings"][:8])
    count = len(data.get("checked_params", []))
    _emit(data, as_json, f"已收录配置项校验：{icon}（{count} 个实际值）\n{findings or '  无异常发现'}")


@app.command("explain-param")
def explain_param(
    name: str = typer.Argument(..., help="Betaflight 参数名或工具内部参数 ID"),
    fw: str = typer.Option(None, "--fw", help="固件版本，用于区分 d_roll 等同名参数的语义"),
    as_json: bool = typer.Option(False, "--json/", help="输出完整 JSON"),
):
    """查询单个参数：说明、默认值、范围、调整影响"""
    data = api.explain_param_api(name, fw)
    if data.get("ok"):
        rng = data.get("range", {})
        span = (f"[{rng['min']}, {rng['max']}]" if "min" in rng
                else "/".join(rng.get("enum", [])))
        summary = (f"{data['param']}（类别 {data['category']}，范围 {span}）\n"
                   f"  {data['desc_zh']}\n"
                   f"  CLI 名：4.5={data['name_on_4_5']} / 2025.12={data['name_on_2025_12']}\n"
                   f"  内置参考值：{data['default_4_5']}")
        _emit(data, as_json, summary)
    else:
        _emit(data, True)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
