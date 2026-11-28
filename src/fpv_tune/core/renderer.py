"""Render paste-ready Betaflight CLI command blocks and rollbacks."""

from __future__ import annotations

from .diff_parser import firmware_name, supported_firmware
from .models import Change, MigrationResult, TunePlan
from .paramdb import ParamDB


def render_set_commands(changes: dict[str, str] | list[tuple[str, str]],
                        fw_version: str = "4.5",
                        title: str | None = None) -> str:
    """Render `set name = value` lines with a save, using target-fw spellings."""
    items = changes.items() if isinstance(changes, dict) else changes
    settings = [f"set {firmware_name(name, fw_version)} = {value}" for name, value in items]
    if not settings:
        return ""
    lines = []
    if title:
        lines.append(f"# {title}")
    lines.extend(settings)
    lines.append("save")
    return "\n".join(lines)


def render_rollback(baseline: dict[str, str], params: list[str],
                    fw_version: str = "4.5") -> str:
    """Commands restoring every touched param to its pre-change value."""
    return render_set_commands([(name, baseline[name]) for name in params if name in baseline],
                               fw_version, "回退：恢复调参前的原值")


def render_plan_commands(plan: TunePlan | MigrationResult, current: dict[str, str],
                         fw_version: str | None) -> None:
    """Only emit an apply/rollback pair for a verified, reversible baseline."""
    changes: list[Change] = plan.changes
    plan.missing_baseline = [change.param for change in changes if change.param not in current]
    if not supported_firmware(fw_version):
        plan.input_warnings.append("请确认受支持的 Betaflight 固件版本，当前仅提供预览")
    if plan.missing_baseline:
        plan.input_warnings.append("部分参数缺少实测原值，无法生成可验证的回退命令。请提供当前档位的 dump")
    if plan.safety.verdict == "blocked" or plan.input_warnings or not changes:
        return
    db = ParamDB()
    for change in changes:
        value = current[change.param]
        valid = (value.isascii() and value.lstrip("+-").isdigit()
                 and db.in_range(change.param, float(value))) if db.is_numeric(change.param) \
            else db.valid_enum(change.param, value)
        if not valid:
            plan.input_warnings.append(f"{change.param} 的原值无法生成有效回退命令，请核对 dump")
            return
    plan.cli_commands = render_set_commands(
        [(change.param, change.to_value) for change in changes], fw_version, "本次调参")
    plan.rollback_commands = render_rollback(current, [change.param for change in changes], fw_version)
