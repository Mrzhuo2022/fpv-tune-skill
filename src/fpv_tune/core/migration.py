"""Hardware-aware tuning migration: scale a reference tune onto a new craft.

Never a raw copy:
1. only tunable-domain parameters migrate (PID/filter/FF/rates/TPA);
   hardware-bound settings (calibration, ESC protocol, resources...) are
   stripped and reported - copying those is the classic cause of
   "copied a dump, crashed the quad".
2. values are scaled by prop diameter / weight (inertia) and KV*battery
   (noise frequency), then clamped to sane factor ranges;
3. the result passes through the safety engine like any other proposal.
"""

from __future__ import annotations

import json
from importlib import resources
from functools import lru_cache
from math import isfinite

from .diff_parser import firmware_family, parse_diff, supported_firmware, supports_param
from .models import Change, CraftSpec, MigrationResult
from .paramdb import ParamDB
from .profiles import typical_auw_g
from .renderer import render_plan_commands
from .safety import SafetyEngine


@lru_cache(maxsize=1)
def _models() -> dict:
    text = resources.files("fpv_tune.data").joinpath("scaling-models.json").read_text("utf-8")
    return json.loads(text)


def _clamp(value: float, bounds: list[float]) -> float:
    return max(bounds[0], min(bounds[1], value))


def _prop_size(craft: CraftSpec) -> float | None:
    return craft.prop_size_in or (craft.frame_size_in if craft.frame_size_in else None)


def _rpm_factor(craft: CraftSpec) -> float | None:
    """Relative motor speed potential: KV * battery cells."""
    if craft.motor_kv and craft.battery_cells:
        return float(craft.motor_kv * craft.battery_cells)
    return None


def _compute_factors(ref: CraftSpec, target: CraftSpec) -> tuple[dict[str, float], list[str]]:
    """Scaling factors + human-readable reasons for each applied factor."""
    models = _models()
    factors: dict[str, float] = {}
    reasons: list[str] = []

    ref_prop = _prop_size(ref)
    tgt_prop = _prop_size(target)
    if ref_prop and tgt_prop and ref_prop != tgt_prop:
        delta_in = tgt_prop - ref_prop
        inertia = models["prop_inertia"]
        factors["p"] = _clamp(1 + inertia["p_factor_per_in"] * delta_in, inertia["clamp"])
        factors["i"] = _clamp(1 + inertia["i_factor_per_in"] * delta_in, inertia["clamp"])
        factors["d"] = _clamp(1 + inertia["d_factor_per_in"] * delta_in, inertia["clamp"])
        factors["dmin"] = _clamp(1 + inertia["dmin_factor_per_in"] * delta_in, inertia["clamp"])
        reasons.append(
            f"桨径 {ref_prop:g}\"→{tgt_prop:g}\"（Δ{delta_in:+g}\"）：惯量变化 → "
            f"P×{factors['p']:.2f} D×{factors['d']:.2f}")

    # weight relative to the typical AUW of each frame size
    ref_typ = typical_auw_g(ref.frame_size_in)
    tgt_typ = typical_auw_g(target.frame_size_in)
    if ref.auw_g and tgt_typ and ref_typ and target.auw_g:
        ref_rel = ref.auw_g / ref_typ
        tgt_rel = target.auw_g / tgt_typ
        if abs(tgt_rel - ref_rel) > 0.08:
            auw_model = models["auw_inertia"]
            factor = _clamp((ref_rel / tgt_rel) ** auw_model["exponent"], auw_model["clamp"])
            factors["p"] = _clamp(factors.get("p", 1.0) * factor, [0.6, 1.5])
            factors["i"] = _clamp(factors.get("i", 1.0) * factor, [0.6, 1.5])
            reasons.append(
                f"相对典型重量：基准机 {ref.auw_g:g}g/{ref_typ:g}g={ref_rel:.2f}，"
                f"目标机 {target.auw_g:g}g/{tgt_typ:g}g={tgt_rel:.2f} → P/I 再×{factor:.2f}")

    ref_rpm = _rpm_factor(ref)
    tgt_rpm = _rpm_factor(target)
    if ref_rpm and tgt_rpm and ref_rpm != tgt_rpm:
        rpm_model = models["rpm_noise_shift"]
        ratio = tgt_rpm / ref_rpm
        factors["hz"] = _clamp(ratio ** rpm_model["exponent"], rpm_model["clamp"])
        reasons.append(
            f"转速潜力 KV×S：{ref_rpm:.0f}→{tgt_rpm:.0f}（×{ratio:.2f}）：噪声频段平移 → "
            f"滤波截止×{factors['hz']:.2f}")

    if ref.style != target.style:
        shift = models["style_shift"].get(target.style, {})
        if shift:
            factors["style"] = 1.0
            reasons.append(f"用途变化 {ref.style}→{target.style}：应用风格档 {shift}")
    return factors, reasons


def migrate_tuning(
    reference_diff: str,
    reference_craft: CraftSpec,
    target_craft: CraftSpec,
    target_config: dict[str, str] | None = None,
    db: ParamDB | None = None,
    engine: SafetyEngine | None = None,
) -> MigrationResult:
    db = db or ParamDB()
    engine = engine or SafetyEngine(db)
    models = _models()
    result = MigrationResult()

    target_fw = target_craft.firmware_version or "4.5"
    result.target_firmware = target_fw

    parsed = parse_diff(reference_diff, reference_craft.firmware_version)
    if parsed.multiple_profiles or parsed.firmware.variant != "betaflight" or not parsed.settings:
        result.ok = False
        result.message = "无法读取基准机配置。请提供 Betaflight 当前档位的单档位 dump"
        return result
    if (not reference_craft.supports_quad_tuning or not target_craft.supports_quad_tuning
            or parsed.airframe not in (None, "quad")):
        result.ok = False
        result.message = "当前迁移模型适用于标准 Betaflight 四轴。该机型需按混控和舵面单独配置"
        result.input_warnings.append(result.message)
        return result
    ref_fw = parsed.firmware.version
    if parsed.renamed_from:
        result.stripped.append(f"基准机 diff 含 {len(parsed.renamed_from)} 个旧版参数名"
                               f"（{ref_fw}），已映射到内部参数 ID")
    if parsed.firmware.version_source == "assumed":
        result.input_warnings.append("基准机配置缺少固件版本头，D 项语义需确认，当前仅提供迁移预览")
    elif not supported_firmware(ref_fw):
        result.input_warnings.append("基准机固件未覆盖参数映射，当前仅提供迁移预览")
    elif (reference_craft.firmware_version
          and firmware_family(reference_craft.firmware_version) != firmware_family(ref_fw)):
        result.input_warnings.append("基准机固件信息与版本头不一致，请核对基准机配置")
    for command in parsed.other_commands:
        if command.split()[0] in ("resource", "map", "feature", "serial", "aux", "vtx"):
            result.stripped.append(f"{command}（硬件或外设配置）")

    # 1. whitelist filter
    migrate: dict[str, str] = {}
    for name, value in parsed.settings.items():
        if db.is_migratable(name) and supports_param(name, target_fw):
            migrate[name] = value
        elif not name.startswith(("resource", "map", "serial")):
            reason = ("非调参域，不迁移" if db.lookup(name)
                      else "不在参数知识库中，为安全起见不迁移（请人工确认是否需要）")
            result.stripped.append(f"{name} = {value}（{reason}）")

    # 2. hardware-premise checks before scaling
    if target_craft.bidirectional_dshot is not True:
        for name in list(migrate):
            if name.startswith("rpm_filter"):
                result.stripped.append(f"{name} = {migrate.pop(name)}（目标机双向 DShot 未开启或未确认）")

    # Rates can use different scales for the same numeric setting.
    if parsed.settings.get("rates_type") != (target_config or {}).get("rates_type") or "rates_type" not in parsed.settings:
        for name in list(migrate):
            if db.category(name) == "rates":
                result.stripped.append(f"{name} = {migrate.pop(name)}（两机 Rates 类型不同或未确认）")

    # 3. scale
    factors, reasons = _compute_factors(reference_craft, target_craft)
    result.scaling_reasons = reasons
    style_shift = (models["style_shift"].get(target_craft.style, {})
                   if reference_craft.style != target_craft.style else {})

    scaled: dict[str, str] = {}
    for name, value in migrate.items():
        category = db.category(name)
        try:
            number = float(value)
        except ValueError:
            scaled[name] = value
            continue
        if not isfinite(number):
            scaled[name] = value
            continue
        factor = 1.0
        if category == "pid":
            if name.endswith("_p_gain"):
                factor = factors.get("p", 1.0)
            elif name.endswith("_i_gain"):
                factor = factors.get("i", 1.0)
            elif name.endswith("_d_gain"):
                factor = factors.get("d", 1.0)
            elif name.endswith("_f_gain"):
                factor = 1.0                      # feedforward not inertia-scaled
        elif category == "dmin":
            factor = factors.get("dmin", 1.0)
        elif category == "filter" and name in models["rpm_noise_shift"]["params"]:
            factor = factors.get("hz", 1.0)
        factor = _clamp(factor, models["scale_clamp"])
        if name in style_shift:
            scaled[name] = str(style_shift[name])
        else:
            new_value = number * factor
            scaled[name] = str(int(round(new_value))) if "." not in str(value) else f"{new_value:g}"

    # 4. safety: baseline = target current config or firmware defaults
    baseline = dict(target_config or {})
    for name, value in db.defaults(target_fw).items():
        baseline.setdefault(name, value)
    final, verdict = engine.check_changes(scaled, baseline, target_craft)
    result.safety = verdict

    # 5. report only params that differ from the target's current/default state
    for name, value in final.items():
        base_value = baseline.get(name)
        if base_value is not None and str(value) != str(base_value):
            source_desc = []
            if str(value) != str(migrate.get(name, value)):
                source_desc.append(f"基准值 {migrate.get(name)} × 缩放")
            else:
                source_desc.append("基准机调校值")
            result.changes.append(Change(
                name, str(base_value), str(value),
                "；".join(source_desc) + (f"（原值 {migrate[name]}）" if str(value) != str(migrate.get(name)) else ""),
                db.category(name)))

    render_plan_commands(result, target_config or {}, target_craft.firmware_version)
    result.first_flight_checklist = [
        "拆桨通电：确认参数写入成功、电机自检正常",
        "悬停测试 20 秒：任何振荡/嘶叫立即降落，执行回退命令",
        "小幅度航线飞行验证操控正常，再逐步加大动作",
        "停桨断电后检查电机温度，发烫时先查原因并恢复备份",
        "建议开黑盒录一次首飞，把日志发回来复核",
    ]
    if verdict.verdict == "blocked":
        result.message = "迁移结果被安全引擎拦截：请先解决 blocked 项（见 safety.findings）"
    else:
        result.message = (
            f"从 {reference_craft.describe() or '基准机'} 迁移 {len(result.changes)} 项到 "
            f"{target_craft.describe() or '目标机'}（基准固件 {ref_fw} → 目标 {target_fw}），"
            f"剥离 {len(result.stripped)} 项不迁移，校验结果 {verdict.verdict}")
    return result
