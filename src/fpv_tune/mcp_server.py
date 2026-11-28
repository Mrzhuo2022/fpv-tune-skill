"""MCP server entry point (thin shell over fpv_tune.api).

Compatible with both mcp>=2.0 (``MCPServer``) and mcp 1.x (``FastMCP``);
both expose the same @tool() decorator and stdio-by-default run().
Tools return JSON strings so behaviour is identical on every client.
"""

from __future__ import annotations

import json

try:  # mcp >= 2.0 (2026-07 spec)
    from mcp.server import MCPServer as _Server
except ImportError:  # mcp 1.x
    try:
        from mcp.server.fastmcp import FastMCP as _Server  # type: ignore
    except ModuleNotFoundError as exc:
        if exc.name != "mcp":
            raise
        raise SystemExit('请先安装 MCP 依赖：python -m pip install -e ".[mcp]"') from exc

from . import api

mcp = _Server("fpv-tune")


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
def parse_diff(diff_text: str) -> str:
    """读取 Betaflight diff/dump 的版本头，转换参数名并列出与内置参考值的差异。"""
    return _json(api.parse_diff_api(diff_text))


@mcp.tool()
def get_profile(
    frame_size_in: float | None = None,
    style: str | None = None,
    motor_kv: int | None = None,
    battery_cells: int | None = None,
    prop_size_in: float | None = None,
    auw_g: float | None = None,
    bidirectional_dshot: bool | None = None,
    firmware_version: str | None = None,
    airframe: str | None = None,
) -> str:
    """按机型硬件给出调参起点（新手第一次调参用这个）。style 可选：
    freestyle/race/cinematic/longrange/toothpick/whoop/cinewhoop。
    返回起点配置、每项理由和注意事项。信息不全时先向用户询问机型。"""
    return _json(api.get_profile_api({
        "frame_size_in": frame_size_in, "style": style, "motor_kv": motor_kv,
        "battery_cells": battery_cells, "prop_size_in": prop_size_in, "auw_g": auw_g,
        "bidirectional_dshot": bidirectional_dshot, "firmware_version": firmware_version,
        "airframe": airframe,
    }))


@mcp.tool()
def diagnose_symptoms(description: str) -> str:
    """根据用户大白话描述的飞行故障诊断调参问题（中/英文均可），例如：
    "电机烫得能煎蛋"、"翻滚之后弹回来"、"一给大油门就嗡嗡抖"、"软绵绵不跟手"。
    返回识别出的症状、原因置信度排序、需要向用户追问的问题、紧急安全警告。"""
    return _json(api.diagnose_api(description))


@mcp.tool()
def analyze_blackbox(log_path: str) -> str:
    """分析黑盒日志文件（.bbl/.bfl/.csv，本地路径）。输出：分油门段振荡频率、
    电机噪声 vs PID 振荡分类、D 项噪声占比、阶跃过冲/回弹、跟踪误差与中文结论。
    日志含 eRPM 时可判断转速相关峰，阶次需要电机极数。扫频段会提供频响估算。
    二进制日志使用可选 bbl 依赖，也可从黑盒查看器导出单段 CSV。"""
    return _json(api.analyze_blackbox_api(log_path))


@mcp.tool()
def compare_blackbox(before_log_path: str, after_log_path: str) -> str:
    """对比调参前后的两份黑盒日志，客观验证这次调整是否有效（调参闭环）。
    逐项量化：振荡强度 dB 变化、过冲、D 项噪声占比、跟踪误差。
    返回 verdict（improved/regressed/mixed/unchanged/inconclusive）和 next_step。"""
    return _json(api.compare_blackbox_api(before_log_path, after_log_path))


@mcp.tool()
def recommend(
    symptom_description: str | None = None,
    log_path: str | None = None,
    diff_text: str | None = None,
    frame_size_in: float | None = None,
    style: str | None = None,
    motor_kv: int | None = None,
    battery_cells: int | None = None,
    firmware_version: str | None = None,
    bidirectional_dshot: bool | None = None,
    airframe: str | None = None,
) -> str:
    """综合症状、黑盒和当前档位的配置，生成一组调参建议。
    先读 stop_and_warn、triage_steps、input_warnings 和 safety。有完整原值且校验通过时给出应用与回退块。"""
    return _json(api.recommend_api(
        craft={
            "frame_size_in": frame_size_in, "style": style, "motor_kv": motor_kv,
            "battery_cells": battery_cells, "firmware_version": firmware_version,
            "bidirectional_dshot": bidirectional_dshot,
            "airframe": airframe,
        },
        diff_text=diff_text,
        symptom_description=symptom_description,
        log_path=log_path,
    ))


@mcp.tool()
def migrate_tuning(
    reference_diff: str,
    ref_frame_size_in: float | None = None,
    ref_motor_kv: int | None = None,
    ref_battery_cells: int | None = None,
    ref_style: str | None = None,
    ref_prop_size_in: float | None = None,
    ref_auw_g: float | None = None,
    target_frame_size_in: float | None = None,
    target_motor_kv: int | None = None,
    target_battery_cells: int | None = None,
    target_style: str | None = None,
    target_prop_size_in: float | None = None,
    target_auw_g: float | None = None,
    target_bidirectional_dshot: bool | None = None,
    target_firmware_version: str | None = None,
    target_diff_text: str | None = None,
    ref_airframe: str | None = None,
    target_airframe: str | None = None,
) -> str:
    """把基准机的调校经验按硬件差异智能迁移到目标机（不是硬拷贝）：
    按桨径/重量（惯量→P/D）、KV×电压（噪声频段→滤波截止）、用途档位缩放；
    硬件相关项（校准/电调/资源）自动剥离；结果强制通过安全校验并附首飞检查单。
    目标机与基准机硬件差异越大，越要谨慎首飞。"""
    return _json(api.migrate_api(
        reference_diff=reference_diff,
        reference_craft={
            "frame_size_in": ref_frame_size_in, "motor_kv": ref_motor_kv,
            "battery_cells": ref_battery_cells, "style": ref_style,
            "prop_size_in": ref_prop_size_in, "auw_g": ref_auw_g,
            "airframe": ref_airframe,
        },
        target_craft={
            "frame_size_in": target_frame_size_in, "motor_kv": target_motor_kv,
            "battery_cells": target_battery_cells, "style": target_style,
            "prop_size_in": target_prop_size_in, "auw_g": target_auw_g,
            "bidirectional_dshot": target_bidirectional_dshot,
            "firmware_version": target_firmware_version,
            "airframe": target_airframe,
        },
        target_diff_text=target_diff_text,
    ))


@mcp.tool()
def check_config(
    diff_text: str | None = None,
    frame_size_in: float | None = None,
    style: str | None = None,
    firmware_version: str | None = None,
    bidirectional_dshot: bool | None = None,
    airframe: str | None = None,
) -> str:
    """安全校验一份配置（diff 文本）：固件值域、PID 硬上限、危险组合
    （如关闭陷波+D>0）、滤波过轻、与默认值的大幅差异。返回
    SAFE/CAUTION/BLOCKED 结论与逐条依据。写参数前建议先跑一次。"""
    return _json(api.check_config_api(
        diff_text=diff_text,
        craft={"frame_size_in": frame_size_in, "style": style,
               "firmware_version": firmware_version,
               "bidirectional_dshot": bidirectional_dshot, "airframe": airframe},
    ))


@mcp.tool()
def explain_param(name: str, firmware_version: str | None = None) -> str:
    """查询参数说明、不同固件的实际 CLI 名与参考值。查询 d_roll 等参数时指定固件版本。"""
    return _json(api.explain_param_api(name, firmware_version))


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
