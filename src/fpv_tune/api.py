"""Shared service layer: one implementation behind both the MCP tools and CLI.

Every function takes plain types (str/dict) and returns a JSON-friendly dict.
This is the only layer the two entry points are allowed to call; they must
not import core modules directly.
"""

from __future__ import annotations

from .core.blackbox_analyzer import analyze
from .core.decode import decode_file
from .core.diagnoser import diagnose
from .core.diff_parser import (
    canonical_name, firmware_family, firmware_name, mixer_setting_airframe, parse_diff,
    supported_firmware,
)
from .core.migration import migrate_tuning
from .core.models import CraftSpec, ParamDifference, ParsedDiff, to_plain
from .core.paramdb import ParamDB
from .core.profiles import get_profile as _get_profile
from .core.safety import SafetyEngine
from .core.tuning_advisor import recommend as _recommend

_db = ParamDB()
_safety = SafetyEngine(_db)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _craft(craft: dict | None) -> CraftSpec:
    return CraftSpec.from_dict(craft)


def _diff_issues(parsed: ParsedDiff) -> dict[str, str]:
    if parsed.firmware.variant != "betaflight":
        return {"unsupported_variant": "配置来自其他固件。请提供 Betaflight 配置"}
    if parsed.multiple_profiles:
        return {"multiple_profiles": "配置包含多个 PID 或 Rates 档位。请在当前档位导出单档位 dump"}
    if not parsed.settings:
        return {"missing_settings": "配置未包含可解析的 set 项。请导出当前档位的 dump"}
    return {}


def _craft_from_diff(diff_text: str, spec: CraftSpec) -> tuple[dict[str, str], dict[str, str]]:
    parsed = parse_diff(diff_text, spec.firmware_version)
    if parsed.airframe and spec.supports_quad_tuning:
        spec.airframe = parsed.airframe
    issues = _diff_issues(parsed)
    if issues:
        return {}, issues
    fw = parsed.firmware
    if fw.version_source == "header":
        if spec.firmware_version and firmware_family(spec.firmware_version) != firmware_family(fw.version):
            return {}, {"firmware_conflict": "机型固件与配置版本头不一致，请核对配置文件"}
        spec.firmware_version = fw.version
    bidir = parsed.settings.get("dshot_bidir", "").upper()
    if bidir in ("ON", "OFF"):
        enabled = bidir == "ON"
        if spec.bidirectional_dshot is not None and spec.bidirectional_dshot != enabled:
            return {}, {"bdshot_conflict": "机型信息与配置中的双向 DShot 状态不一致"}
        spec.bidirectional_dshot = enabled
    return parsed.settings, issues


def _summary_against_defaults(settings: dict[str, str], fw: str) -> list[ParamDifference]:
    defaults = _db.defaults(fw)
    diffs: list[ParamDifference] = []
    for name, value in settings.items():
        default = defaults.get(name)
        if default is not None and default != str(value) and _db.lookup(name):
            diffs.append(ParamDifference(name, str(value), default, _db.category(name)))
    order = {"pid": 0, "dmin": 1, "filter": 2, "feedforward": 3, "tpa": 4, "rates": 5, "iterm": 6}
    diffs.sort(key=lambda d: order.get(d.category, 9))
    return diffs


# ---------------------------------------------------------------------------
# tool implementations
# ---------------------------------------------------------------------------

def parse_diff_api(diff_text: str) -> dict:
    parsed = parse_diff(diff_text or "")
    fw = parsed.firmware.version
    issues = _diff_issues(parsed)
    return {
        "ok": not issues,
        "firmware": to_plain(parsed.firmware),
        "settings": parsed.settings,
        "differences_vs_default": [
            {"param": d.param, "current": d.current, "default": d.default, "category": d.category}
            for d in _summary_against_defaults(parsed.settings, fw)],
        "legacy_names_mapped": parsed.renamed_from,
        "non_set_commands": parsed.other_commands,
        "airframe": parsed.airframe,
        "input_warnings": list(issues.values()),
    }


def get_profile_api(craft: dict | None) -> dict:
    return _get_profile(_craft(craft), _db)


def diagnose_api(description: str) -> dict:
    return to_plain(diagnose(description))


def analyze_blackbox_api(log_path: str) -> dict:
    try:
        log = decode_file(log_path)
        report = analyze(log)
        return to_plain(report)
    except (OSError, ValueError) as exc:
        return {"ok": False, "message": str(exc)}


def compare_blackbox_api(before_path: str, after_path: str) -> dict:
    """Compare two logs (before vs after a tuning change)."""
    from .core.compare import compare_reports
    try:
        before = analyze(decode_file(before_path))
        after = analyze(decode_file(after_path))
    except (OSError, ValueError) as exc:
        return {"ok": False, "message": str(exc)}
    result = compare_reports(before, after)
    result["before_summary"] = before.summary
    result["after_summary"] = after.summary
    return result


def recommend_api(
    craft: dict | None = None,
    diff_text: str | None = None,
    symptom_description: str | None = None,
    log_path: str | None = None,
) -> dict:
    spec = _craft(craft)
    settings, issues = _craft_from_diff(diff_text, spec) if diff_text is not None else ({}, {})

    diagnosis = diagnose(symptom_description) if symptom_description else None
    if diagnosis and not diagnosis.ok:
        diagnosis = None

    report = None
    if log_path:
        try:
            poles = settings.get("motor_poles", "")
            report = analyze(decode_file(log_path), int(poles) if poles.isascii() and poles.isdigit() else None)
            if not report.ok:
                issues["log_failed"] = f"黑盒分析失败：{report.message}"
                report = None
            elif (log_fw := report.log_info.get("firmware")) and spec.firmware_version:
                configured_fw = spec.firmware_version
                if (firmware_family(log_fw) != firmware_family(configured_fw)
                        or configured_fw.count(".") == 2 and configured_fw != log_fw):
                    issues["log_firmware_conflict"] = (
                        f"黑盒记录的固件 {log_fw} 与当前配置 {configured_fw} 不一致"
                    )
                    report = None
        except (OSError, ValueError) as exc:
            issues["log_failed"] = f"黑盒分析失败：{exc}"

    plan = _recommend(spec, settings or None, diagnosis, report, _db, _safety)
    plan.input_warnings = list(issues.values()) + plan.input_warnings
    if issues:
        plan.cli_commands = plan.rollback_commands = ""
    return to_plain(plan)


def migrate_api(
    reference_diff: str,
    reference_craft: dict | None,
    target_craft: dict | None,
    target_diff_text: str | None = None,
) -> dict:
    target = _craft(target_craft)
    target_settings, issues = _craft_from_diff(target_diff_text, target) \
        if target_diff_text is not None else ({}, {})
    result = migrate_tuning(reference_diff, _craft(reference_craft), target,
                            target_settings or None, _db, _safety)
    result.input_warnings = list(issues.values()) + result.input_warnings
    if issues:
        result.cli_commands = result.rollback_commands = ""
    return to_plain(result)


def check_config_api(diff_text: str | None = None,
                     settings: dict[str, str] | None = None,
                     craft: dict | None = None) -> dict:
    spec = _craft(craft)
    issues: dict[str, str] = {}
    if diff_text is not None:
        settings, issues = _craft_from_diff(diff_text, spec)
    elif settings:
        settings = {canonical_name(name, spec.firmware_version): value for name, value in settings.items()}
        if spec.supports_quad_tuning and (airframe := mixer_setting_airframe(settings)):
            spec.airframe = airframe
    else:
        issues["missing_settings"] = "请提供当前档位的配置文件或参数"
    if spec.firmware_version and not supported_firmware(spec.firmware_version):
        issues["unsupported_firmware"] = "该 Betaflight 固件版本尚未覆盖安全校验"
    if not spec.supports_quad_tuning:
        issues["unsupported_airframe"] = "该机型需要按专用混控或飞行模式核对，四轴数值规则不适用"
    if issues:
        return {
            "verdict": "blocked",
            "findings": [{"level": "blocked", "rule": key, "message": message, "param": None}
                         for key, message in issues.items()],
            "checked_params": [],
            "unchecked_params": sorted(settings or {}),
            "differences_vs_default": [],
        }
    settings = settings or {}
    verdict = _safety.validate_config(settings, spec)
    return {
        "verdict": verdict.verdict,
        "checked_params": sorted(name for name in settings if _db.lookup(name)),
        "unchecked_params": sorted(name for name in settings if not _db.lookup(name)),
        "findings": to_plain(verdict.findings),
        "differences_vs_default": [
            {"param": d.param, "current": d.current, "default": d.default}
            for d in _summary_against_defaults(settings, spec.firmware_version or "4.5")][:20],
    }


def explain_param_api(name: str, firmware_version: str | None = None) -> dict:
    resolved = _db.find(canonical_name(name, firmware_version))
    if resolved is None:
        return {"ok": False,
                "message": f"未收录参数 {name}。可用 Betaflight CLI 的 get 查询固件实际支持的参数"}
    searched, canonical = resolved
    return {
        "ok": True,
        "param": searched,
        "category": canonical.get("category"),
        "default_4_5": _db.defaults("4.5").get(searched),
        "default_4_6": _db.defaults("4.6.0").get(searched),
        "default_2025_12": _db.defaults("2025.12").get(searched),
        "default_2026_6": _db.defaults("2026.6").get(searched),
        "name_resolution_note": ("d_roll/d_pitch/d_yaw 在 2025.12 起表示基础 D。可指定固件版本查询"
                                 if firmware_version is None and name in ("d_roll", "d_pitch", "d_yaw") else ""),
        "range": {"min": canonical.get("min"), "max": canonical.get("max")}
        if "min" in canonical else
        {"enum": canonical.get("enum")},
        "legacy_name": canonical.get("legacy"),
        "name_on_4_5": firmware_name(searched, "4.5"),
        "name_on_4_6": firmware_name(searched, "4.6"),
        "name_on_2025_12": firmware_name(searched, "2025.12"),
        "name_on_2026_6": firmware_name(searched, "2026.6"),
        "desc_zh": canonical.get("desc_zh"),
        "desc_en": canonical.get("desc_en"),
        "migratable": _db.is_migratable(searched),
    }
