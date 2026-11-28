"""Three-layer safety engine. Every tuning proposal passes through here.

Layer 1 - hard validation (BLOCKED):
    values outside firmware-legal ranges are corrected or the whole change is
    refused when it cannot be corrected (dangerous combinations).

Layer 2 - amplitude validation (CAUTION + auto-clamp):
    a single tuning step may not change P more than +/-25%, D/I/FF +/-30%,
    filter cutoffs +/-40% versus the baseline (current or firmware defaults).
    Filter cutoffs also have absolute floors below which D-term noise would
    cook motors. Violations are clamped, never silently applied.

Layer 3 - premise validation (WARNING / assumption):
    hardware facts the tool could not verify (bidirectional DShot, firmware
    version, ESC protocol) are surfaced as assumptions the user must confirm.
"""

from __future__ import annotations

from math import ceil, floor, isfinite

from .models import (
    AXES,
    Clamp,
    CraftSpec,
    SafetyFinding,
    SafetyVerdict,
)
from .paramdb import ParamDB


def _num(settings: dict[str, str], key: str, default: float | None = None) -> float | None:
    try:
        value = float(settings[key])
        return value if isfinite(value) else default
    except (KeyError, ValueError, TypeError):
        return default


class SafetyEngine:
    def __init__(self, db: ParamDB | None = None) -> None:
        self.db = db or ParamDB()

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _worst(verdict: SafetyVerdict) -> str:
        if any(f.level == "blocked" for f in verdict.findings):
            return "blocked"
        if any(f.level in ("caution", "warning") for f in verdict.findings):
            return "caution"
        return "safe"

    def _finalize(self, verdict: SafetyVerdict) -> SafetyVerdict:
        verdict.verdict = self._worst(verdict)
        return verdict

    def _premise_findings(self, craft: CraftSpec | None) -> list[SafetyFinding]:
        findings: list[SafetyFinding] = []
        if craft is None:
            findings.append(SafetyFinding(
                "warning", "craft_unknown",
                "未提供机型硬件信息，安全校验按 5 寸花飞机假设进行，请确认机型后重新校验"))
        else:
            if craft.bidirectional_dshot is None:
                findings.append(SafetyFinding(
                    "warning", "bdshot_unknown",
                    "未确认目标机是否开启双向 DShot（Bidirectional DShot）。"
                    "未开启时 RPM 滤波不生效，噪声防护会明显变弱"))
            if craft.firmware_version is None:
                findings.append(SafetyFinding(
                    "warning", "fw_unknown",
                    "未提供固件版本；参数名与默认值按 Betaflight 4.5 处理"))
        return findings

    # ------------------------------------------------------------------
    # layer 1+2: validate a proposed set of changes against a baseline
    # ------------------------------------------------------------------

    def check_changes(
        self,
        proposed: dict[str, str],
        baseline: dict[str, str],
        craft: CraftSpec | None = None,
    ) -> tuple[dict[str, str], SafetyVerdict]:
        """Validate and auto-correct proposed settings.

        Returns the corrected proposal plus the verdict. Only *proposed*
        parameters are checked; ``baseline`` supplies the reference values
        (current craft config or firmware defaults).
        """
        verdict = SafetyVerdict()
        final: dict[str, str] = dict(proposed)
        defaults = self.db.defaults(craft.firmware_version if craft else "4.5")

        for name, raw_value in proposed.items():
            meta = self.db.lookup(name)
            if meta is None:
                verdict.findings.append(SafetyFinding(
                    "warning", "unknown_param",
                    f"参数 {name} 不在知识库中，未做安全校验，请人工确认", name))
                continue

            # enum params: validate membership only
            if not self.db.is_numeric(name):
                if not self.db.valid_enum(name, raw_value):
                    verdict.findings.append(SafetyFinding(
                        "blocked", "bad_enum_value",
                        f"{name} = {raw_value} 不是合法取值（可选：{', '.join(meta['enum'])}），"
                        "已拒绝该修改（保留原值）", name))
                    final[name] = baseline.get(name, defaults.get(name, raw_value))
                continue

            try:
                value = float(raw_value)
            except (TypeError, ValueError):
                verdict.findings.append(SafetyFinding(
                    "blocked", "bad_numeric_value",
                    f"{name} = {raw_value!r} 不是数字", name))
                continue
            if not isfinite(value) or not value.is_integer() or not str(raw_value).strip().lstrip("+-").isdigit():
                verdict.findings.append(SafetyFinding(
                    "blocked", "bad_numeric_value", f"{name} = {raw_value!r} 需要整数", name))
                continue

            corrected = value

            def _reject_to_baseline(reason: SafetyFinding) -> None:
                verdict.findings.append(reason)
                fallback = baseline.get(name, defaults.get(name, raw_value))
                final[name] = fallback

            # firmware-legal range
            if not self.db.in_range(name, value):
                corrected = self.db.clamp_to_range(name, value)
                verdict.findings.append(SafetyFinding(
                    "caution", "range_clamped",
                    f"{name} = {raw_value} 超出固件合法范围 "
                    f"[{meta['min']}, {meta['max']}]，已自动修正为 {corrected:g}", name))
                verdict.clamps.append(Clamp(name, str(raw_value), f"{corrected:g}"))

            # absolute hard caps on PID gains (tuning wisdom, not firmware limits)
            caps = self.db.hard_caps
            category = meta["category"]
            if category == "pid" and name.endswith("_p_gain"):
                if corrected > caps["p_gain_block"]:
                    _reject_to_baseline(SafetyFinding(
                        "blocked", "p_cap_exceeded",
                        f"{name} = {corrected:g} 超过硬上限 {caps['p_gain_block']:.0f}，"
                        "几乎必然振荡失控，已拒绝该修改（保留原值）", name))
                    continue
                if corrected > caps["p_gain_caution"]:
                    clamped = min(corrected, caps["p_gain_caution"])
                    verdict.findings.append(SafetyFinding(
                        "caution", "p_cap_clamped",
                        f"{name} = {corrected:g} 超过警戒值 {caps['p_gain_caution']:.0f}，"
                        f"已限制为 {clamped:g}（过高的 P 会导致高频振荡和电机过热）", name))
                    verdict.clamps.append(Clamp(name, f"{corrected:g}", f"{clamped:g}"))
                    corrected = clamped
            if category == "pid" and name.endswith("_d_gain"):
                if corrected > caps["d_gain_block"]:
                    _reject_to_baseline(SafetyFinding(
                        "blocked", "d_cap_exceeded",
                        f"{name} = {corrected:g} 超过硬上限 {caps['d_gain_block']:.0f}，"
                        "噪声会被剧烈放大导致电机烧毁，已拒绝该修改（保留原值）", name))
                    continue
                if corrected > caps["d_gain_caution"]:
                    clamped = min(corrected, caps["d_gain_caution"])
                    verdict.findings.append(SafetyFinding(
                        "caution", "d_cap_clamped",
                        f"{name} = {corrected:g} 超过警戒值 {caps['d_gain_caution']:.0f}，"
                        f"已限制为 {clamped:g}（过高的 D 会放大噪声使电机发烫）", name))
                    verdict.clamps.append(Clamp(name, f"{corrected:g}", f"{clamped:g}"))
                    corrected = clamped
            if category == "pid" and name.endswith("_f_gain"):
                if corrected > caps["f_gain_block"]:
                    _reject_to_baseline(SafetyFinding(
                        "blocked", "f_cap_exceeded",
                        f"{name} = {corrected:g} 超过硬上限 {caps['f_gain_block']:.0f}，"
                        "已拒绝该修改（保留原值）", name))
                    continue

            # Limit a step around its initial value, without crossing hard bounds.
            ref = _num(baseline, name)
            if ref is None:
                dflt = defaults.get(name)
                if dflt is not None:
                    try:
                        ref = float(dflt)
                    except ValueError:
                        ref = None
            if ref is not None and ref > 0:
                amp = self._amplitude_limit(category, name)
                if amp is not None:
                    lo = ceil(ref * (1 - amp) - 1e-9)
                    hi = floor(ref * (1 + amp) + 1e-9)
                    if corrected < lo or corrected > hi:
                        clamped = max(lo, min(hi, corrected))
                        if (value > ref and clamped < ref) or (value < ref and clamped > ref):
                            clamped = ref
                        verdict.findings.append(SafetyFinding(
                            "caution", "amplitude_clamped",
                            f"{name} 从 {ref:g} 调到 {corrected:g} 超出单次安全幅度 "
                            f"（±{amp:.0%}），已限制为 {clamped:g}。调参请小步迭代",
                            name))
                        verdict.clamps.append(Clamp(name, f"{corrected:g}", f"{clamped:g}"))
                        corrected = clamped
                    corrected = self.db.clamp_to_range(name, corrected)
                    if name.endswith(("_p_gain", "_d_gain")):
                        ceiling = caps["p_gain_caution" if name.endswith("_p_gain") else "d_gain_caution"]
                        if corrected > ceiling:
                            verdict.findings.append(SafetyFinding(
                                "blocked", "unsafe_baseline", f"{name} 原值过高，无法在单步幅度内恢复", name))
                            continue

            # layer 2b: absolute filter floors
            floors = self.db.floor_hz
            if name in floors and corrected > 0 and corrected < floors[name]:
                if ref is not None and 0 < ref < floors[name]:
                    verdict.findings.append(SafetyFinding(
                        "blocked", "unsafe_filter_baseline",
                        f"{name} 原值低于工具参考下限，需人工核对已有滤波", name))
                    continue
                verdict.findings.append(SafetyFinding(
                    "caution", "filter_floor",
                    f"{name} = {corrected:g} 低于安全下限 {floors[name]:.0f} Hz，"
                    "已上调，以限制过低截止频率带来的延迟", name))
                verdict.clamps.append(Clamp(name, f"{corrected:g}", f"{floors[name]:g}"))
                corrected = float(floors[name])

            final[name] = str(int(round(corrected)))

        # keep clamp records consistent with the final formatted values
        for clamp in verdict.clamps:
            if clamp.param in final and clamp.clamped_to != final[clamp.param]:
                clamp.clamped_to = final[clamp.param]

        # combination rules evaluated on the FINAL value set
        merged = defaults | baseline
        merged.update(final)
        verdict.findings.extend(self._combination_findings(merged, craft))
        verdict.findings.extend(self._premise_findings(craft))
        return final, self._finalize(verdict)

    def _amplitude_limit(self, category: str, name: str) -> float | None:
        amp = self.db.amplitude_limits
        if category == "pid":
            if name.endswith("_p_gain"):
                return amp["pid_p"]
            if name.endswith("_i_gain"):
                return amp["pid_i"]
            if name.endswith("_d_gain"):
                return amp["pid_d"]
            if name.endswith("_f_gain"):
                return amp["feedforward"]
            return None
        if category == "feedforward":
            return amp["feedforward"]
        if category == "dmin" and name in {f"d_min_{axis}" for axis in AXES}:
            return amp["pid_d"]
        if category == "filter":
            return None if name in ("dyn_notch_count", "rpm_filter_harmonics", "dyn_notch_q",
                                    "rpm_filter_q") else amp["filter_hz"]
        return None

    # ------------------------------------------------------------------
    # layer 1 (combinations): dangerous value combinations
    # ------------------------------------------------------------------

    def _combination_findings(self, settings: dict[str, str], craft: CraftSpec | None) -> list[SafetyFinding]:
        findings: list[SafetyFinding] = []
        rpm_harmonics = _num(settings, "rpm_filter_harmonics", 3)
        dyn_notch_count = _num(settings, "dyn_notch_count", 3)
        dterm_max = (_num(settings, "dterm_lpf1_dyn_max_hz", 150)
                     if _num(settings, "dterm_lpf1_dyn_min_hz", 75)
                     else _num(settings, "dterm_lpf1_static_hz", 75))
        dterm_l2 = _num(settings, "dterm_lpf2_static_hz", 150)
        light = self.db.light_filter_threshold_hz
        effective_d = max(_num(settings, name, 0) for axis in AXES
                          for name in (f"{axis}_d_gain", f"d_min_{axis}"))

        no_rpm = not rpm_harmonics or craft is None or craft.bidirectional_dshot is not True
        no_notches = no_rpm and not dyn_notch_count
        light_dterm = all(not cutoff or cutoff > 2 * light for cutoff in (dterm_max, dterm_l2))

        if no_notches and effective_d > 0:
            findings.append(SafetyFinding(
                "blocked", "no_notch_with_d",
                "RPM 滤波与动态陷波同时关闭，且 D 项不为 0：电机噪声没有任何陷波保护，"
                "D 项会把噪声放大后直接灌进电机（典型后果：电机滚烫甚至烧毁）。"
                "请至少开启 dyn_notch_count ≥ 1 或 rpm_filter_harmonics ≥ 1，或将 D 项降为 0"))
        elif no_rpm and light_dterm and effective_d > 0:
            findings.append(SafetyFinding(
                "caution", "no_rpm_light_filter",
                "RPM 滤波未生效或未确认，且 D 项低通关闭或截止频率偏高。请核对滤波配置"))

        for prefix in ("gyro_lpf1_dyn", "dterm_lpf1_dyn", "dyn_notch"):
            low = _num(settings, f"{prefix}_min_hz")
            high = _num(settings, f"{prefix}_max_hz")
            if low and (high is not None and low > high):
                findings.append(SafetyFinding(
                    "blocked", "filter_min_above_max", f"{prefix} 的最小频率 {low:g} Hz 高于最大频率 {high:g} Hz",
                    f"{prefix}_min_hz"))

        # TPA sanity
        tpa_rate = _num(settings, "tpa_rate", 65)
        if tpa_rate is not None and tpa_rate > 90:
            findings.append(SafetyFinding(
                "warning", "tpa_very_high",
                f"tpa_rate = {tpa_rate:g} 非常高，全油门时 PID 会被大幅削弱，"
                "高速飞行可能变得松散失控。常见范围 50-75"))

        # d_min > d full is meaningless / risky
        for axis in AXES:
            d = _num(settings, f"{axis}_d_gain", 0) or 0
            dmin = _num(settings, f"d_min_{axis}", 0) or 0
            if dmin > d:
                findings.append(SafetyFinding(
                    "blocked", "dmin_above_d",
                    f"{axis} 轴基础 D ({dmin:g}) 高于峰值 D ({d:g})，请核对这一对参数"))
        return findings

    # ------------------------------------------------------------------
    # static validation of a whole config (no baseline needed)
    # ------------------------------------------------------------------

    def validate_config(
        self,
        settings: dict[str, str],
        craft: CraftSpec | None = None,
    ) -> SafetyVerdict:
        """Layered static check of a complete configuration."""
        verdict = SafetyVerdict()
        defaults = self.db.defaults(craft.firmware_version if craft else "4.5")
        if not any(self.db.lookup(name) for name in settings):
            verdict.findings.append(SafetyFinding(
                "blocked", "no_known_settings", "配置里没有本工具能够校验的参数"))

        for name, raw in settings.items():
            meta = self.db.lookup(name)
            if meta is None:
                continue
            if self.db.is_numeric(name):
                try:
                    value = float(raw)
                except (TypeError, ValueError):
                    verdict.findings.append(SafetyFinding(
                        "blocked", "bad_numeric_value",
                        f"{name} = {raw!r} 不是数字", name))
                    continue
                if not isfinite(value) or not value.is_integer() or not str(raw).strip().lstrip("+-").isdigit():
                    verdict.findings.append(SafetyFinding(
                        "blocked", "bad_numeric_value", f"{name} = {raw!r} 需要整数", name))
                    continue
                if not self.db.in_range(name, value):
                    verdict.findings.append(SafetyFinding(
                        "blocked", "range_exceeded",
                        f"{name} = {raw} 超出固件合法范围 [{meta['min']}, {meta['max']}]",
                        name))
                caps = self.db.hard_caps
                if meta["category"] == "pid" and name.endswith("_p_gain") \
                        and value > caps["p_gain_block"]:
                    verdict.findings.append(SafetyFinding(
                        "blocked", "p_cap_exceeded",
                        f"{name} = {value:g} 超过硬上限 {caps['p_gain_block']:.0f}，"
                        "几乎必然振荡失控", name))
                if meta["category"] == "pid" and name.endswith("_d_gain") \
                        and value > caps["d_gain_block"]:
                    verdict.findings.append(SafetyFinding(
                        "blocked", "d_cap_exceeded",
                        f"{name} = {value:g} 超过硬上限 {caps['d_gain_block']:.0f}，"
                        "电机有过热烧毁风险", name))
            else:
                if not self.db.valid_enum(name, raw):
                    verdict.findings.append(SafetyFinding(
                        "blocked", "bad_enum_value",
                        f"{name} = {raw} 不是合法取值（可选：{', '.join(meta['enum'])}）",
                        name))

        verdict.findings.extend(self._combination_findings(defaults | settings, craft))
        verdict.findings.extend(self._premise_findings(craft))

        # compare against defaults for context
        for name, default in defaults.items():
            cur = settings.get(name)
            if cur is not None and self.db.is_numeric(name):
                try:
                    cur_v, def_v = float(cur), float(default)
                except ValueError:
                    continue
                if def_v > 0 and abs(cur_v - def_v) / def_v > 0.5:
                    verdict.findings.append(SafetyFinding(
                        "info", "differs_from_default",
                        f"{name} = {cur_v:g} 与默认值 {def_v:g} 差异超过 50%，"
                        "确认这是有意为之", name))
        return self._finalize(verdict)
