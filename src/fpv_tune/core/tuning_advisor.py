"""Tuning advisor: merge symptom intents + blackbox findings into one safe plan.

Sources of intent:
- structured symptom matches (from diagnoser / symptom knowledge base)
- structured blackbox analysis (AnalysisReport)

Conflicting intents for the same parameter are resolved conservatively: the
smallest change wins. Every proposal is then clamped by the safety engine.
"""

from __future__ import annotations

from dataclasses import dataclass

from .diff_parser import supports_param
from .models import (
    AnalysisReport,
    Change,
    CraftSpec,
    DiagnosisReport,
    TunePlan,
)
from .paramdb import ParamDB
from .renderer import render_plan_commands
from .safety import SafetyEngine

VERIFICATION_STEPS = [
    "拆桨！先在地面通电确认参数生效、电机自检正常（重要）",
    "装桨起飞后先悬停 10 秒：听电机是否安静、手感是否正常",
    "悬停稳定后用小幅动作复现原症状，出现异常立即降落",
    "降落、停桨并断电后检查各电机温度",
    "每次只改这一组参数：把感受（或新黑盒日志）反馈回来再决定下一步",
]


@dataclass
class Intent:
    param: str
    op: str            # scale | delta | set
    value: float
    reason: str
    source: str        # symptom:<id> | report:<rule>


def _intents_from_symptoms(diagnosis: DiagnosisReport) -> list[Intent]:
    intents: list[Intent] = []
    from .diagnoser import adjustment_rules_for
    symptom_ids = [m.matched_symptom for m in diagnosis.matches]
    for adj in adjustment_rules_for(symptom_ids):
        intents.append(Intent(
            adj["param"], adj["op"], float(adj["value"]), adj.get("reason", ""),
            "symptom:" + adj["param"]))
    return intents


def _intents_from_report(report: AnalysisReport,
                         baseline: dict[str, str] | None = None) -> list[Intent]:
    baseline = baseline or {}
    intents: list[Intent] = []

    # eRPM-locked motor noise can justify enabling RPM filtering.
    harmonic_orders = [h.get("harmonic_order") for h in report.motor_harmonics]
    if any(order is not None and any(abs(order - n) <= 0.2 for n in (1, 2, 3))
           for order in harmonic_orders):
        harmonics_on = str(baseline.get("rpm_filter_harmonics", "3")) not in ("0", "OFF")
        if not harmonics_on:
            intents.append(Intent(
                "rpm_filter_harmonics", "set", 3,
                "日志中电机噪声与转速锁定（eRPM 谐波分析）：开启 RPM 滤波可精确消除"
                "（前提：双向 DShot）", "report:erpm_harmonics"))

    # idle-derived rpm_filter_min_hz floor (decided against the craft's config)
    advice = report.rpm_min_hz_advice
    if (advice and advice.get("suggested_rpm_filter_min_hz")
            and baseline.get("rpm_filter_harmonics") not in ("0", "OFF")):
        try:
            current_min_hz = float(baseline.get("rpm_filter_min_hz", "100"))
        except (TypeError, ValueError):
            current_min_hz = 100.0
        idle_f0 = float(advice["idle_fundamental_hz"])
        suggested = float(advice["suggested_rpm_filter_min_hz"])
        if current_min_hz > idle_f0:
            intents.append(Intent(
                "rpm_filter_min_hz", "set", suggested,
                f"当前 rpm_filter_min_hz = {current_min_hz:.0f} 高于怠速电机噪声基频 "
                f"{idle_f0:.0f}Hz：怠速/低速时 1 阶噪声会漏过陷波（大桨低怠速机型常见）",
                "report:rpm_min_hz"))

    # Prefer the active D-term low-pass cutoff when the high-frequency fraction is large.
    dterm_cutoff = "dterm_lpf1_dyn_max_hz"
    if baseline.get("dterm_lpf1_dyn_min_hz") == "0":
        dterm_cutoff = ("dterm_lpf1_static_hz" if baseline.get("dterm_lpf1_static_hz") != "0"
                        else "dterm_lpf2_static_hz")

    # Stable oscillation on an axis -> P down or stronger filtering.
    stable_axes: dict[str, float] = {}
    for axis in ("roll", "pitch"):
        peaks = {}
        for peak in report.oscillations:
            if peak.axis == axis and peak.source == "gyro":
                peaks.setdefault(peak.throttle_band, peak.freq_hz)
        band_freqs = [f for band, f in peaks.items() if band != "full"]
        if len(band_freqs) < 2:
            continue
        if len(band_freqs) >= 2:
            drift = (max(band_freqs) - min(band_freqs)) / max(band_freqs)
            if drift > 0.25:
                continue                      # motor noise, see below
        stable_axes[axis] = max(band_freqs)

    d_noise_high = max(report.noise.d_noise_ratio.values(), default=0.0) >= 0.45
    for axis, freq in stable_axes.items():
        if d_noise_high:
            intents.append(Intent(
                dterm_cutoff, "scale", 0.85,
                f"{axis} 轴 {freq:.0f}Hz 稳定振荡且 D 项噪声占比高：先加重滤波",
                "report:stable_osc"))
        else:
            intents.append(Intent(
                f"{axis}_p_gain", "scale", 0.88,
                f"{axis} 轴 {freq:.0f}Hz 稳定振荡：降低 P 消除自激",
                "report:stable_osc"))

    # D-term noise pressure alone
    if d_noise_high and not stable_axes:
        intents.append(Intent(
            dterm_cutoff, "scale", 0.85,
            "D 项高频噪声占比过高：加重滤波保护电机", "report:d_noise"))

    drifting = any("电机噪声特征" in f for f in report.findings)

    # step response
    for sr in report.step_response:
        if not d_noise_high and sr.overshoot_pct is not None and sr.overshoot_pct >= 25:
            intents.append(Intent(
                f"{sr.axis}_d_gain", "scale", 1.15,
                f"{sr.axis} 轴阶跃过冲 {sr.overshoot_pct:.0f}%：增加 D 阻尼", "report:overshoot"))
            if sr.bounce_count is not None and sr.bounce_count >= 1:
                intents.append(Intent(
                    "feedforward_boost", "scale", 0.7,
                    f"{sr.axis} 轴翻转回弹 {sr.bounce_count:.1f} 次：降低前馈 boost", "report:bounce"))

    # throttle-band-only oscillation
    gyro_bands = {p.throttle_band for p in report.oscillations if p.source == "gyro"}
    high_only = (not drifting and not report.motor_harmonics and gyro_bands == {"high"}
                 and {"low", "mid", "high"} <= set(report.log_info.get("spectrum_bands", [])))
    if high_only:
        intents.append(Intent(
            "tpa_rate", "delta", 10,
            "振荡只在高油门段：提高 TPA 而不是全面降 PID", "report:tpa"))

    # soft tracking without overshoot
    for step in report.step_response:
        axis = step.axis
        if (axis in ("roll", "pitch") and report.tracking.rms_error.get(axis, 0) >= 80
                and step.overshoot_pct is not None and step.overshoot_pct < 20):
            intents.append(Intent(
                f"{axis}_f_gain", "scale", 1.1,
                f"{axis} 轴跟踪误差偏大且无过冲：小幅提升前馈", "report:tracking"))
    return intents


def _adjustment_group(param: str, db: ParamDB) -> str:
    if param.startswith("rpm_filter_"):
        return "rpm_filter"
    if param.startswith("dterm_lpf"):
        return "dterm_filter"
    if param.endswith(("_p_gain", "_i_gain", "_d_gain", "_f_gain")):
        return param[-6:]
    if param.startswith("d_min_"):
        return "d_gain"
    return db.category(param)


def _apply_intents(baseline: dict[str, str], intents: list[Intent],
                   db: ParamDB) -> tuple[dict[str, str], dict[str, Intent]]:
    """Resolve conflicts conservatively (smallest change wins) and apply.

    Returns (proposed_values, chosen_intent_per_param) so callers can report
    the reason of the intent that actually won.
    """
    by_param: dict[str, list[Intent]] = {}
    for intent in intents:
        if db.lookup(intent.param) is None:
            continue
        by_param.setdefault(intent.param, []).append(intent)

    proposed: dict[str, str] = {}
    chosen: dict[str, Intent] = {}
    for param, intents_for_param in by_param.items():
        base_text = baseline.get(param)
        if base_text is None:
            continue                       # only adjust params we know the current value of
        try:
            base = int(base_text)
        except (TypeError, ValueError):
            continue

        def outcome(intent: Intent) -> float:
            if intent.op == "scale":
                return base * intent.value
            if intent.op == "delta":
                return base + intent.value
            return intent.value

        # conservative pick: the candidate closest to the current value
        best = min(intents_for_param, key=lambda it: abs(outcome(it) - base))
        value = outcome(best)
        if int(round(value)) == base:
            continue
        proposed[param] = str(int(round(value)))
        chosen[param] = best
    if proposed:
        group = _adjustment_group(next(iter(proposed)), db)
        proposed = {name: value for name, value in proposed.items()
                    if _adjustment_group(name, db) == group}
    return proposed, chosen


def recommend(
    craft: CraftSpec | None,
    current_config: dict[str, str] | None,
    diagnosis: DiagnosisReport | None = None,
    report: AnalysisReport | None = None,
    db: ParamDB | None = None,
    engine: SafetyEngine | None = None,
) -> TunePlan:
    """Build one safety-checked tuning step from any combination of inputs."""
    db = db or ParamDB()
    engine = engine or SafetyEngine(db)
    craft = craft or CraftSpec()
    fw = craft.firmware_version or "4.5"

    baseline = dict(current_config or {})
    for name, value in db.defaults(fw).items():
        baseline.setdefault(name, value)

    intents: list[Intent] = []
    if report and report.ok:
        intents.extend(_intents_from_report(report, baseline))
    if diagnosis and diagnosis.ok:
        intents.extend(_intents_from_symptoms(diagnosis))

    plan = TunePlan()
    if diagnosis and diagnosis.stop_and_warn:
        plan.stop_and_warn = diagnosis.stop_and_warn
        plan.triage_steps = diagnosis.triage_steps
        plan.followup_questions = diagnosis.followup_questions[:3]
        plan.summary = "先停飞并排查故障，排除异常后再考虑调参"
        return plan
    if diagnosis and diagnosis.triage_steps:
        plan.triage_steps = diagnosis.triage_steps
        plan.followup_questions = diagnosis.followup_questions[:3]
        plan.summary = "先检查症状对应的系统，再决定是否需要调整飞控参数"
        return plan
    if not craft.supports_quad_tuning:
        plan.summary = "该机型进入专项排查。可解读日志与配置，数值调校需用机型专用流程"
        plan.input_warnings.append(f"当前机型或混控为 {craft.airframe}，标准四轴参数方案不适用")
        return plan

    intents = [intent for intent in intents if supports_param(intent.param, fw)
               and (not intent.param.startswith("rpm_filter_") or craft.bidirectional_dshot is True)]
    if report and max(report.noise.d_noise_ratio.values(), default=0.0) >= 0.45:
        intents = [intent for intent in intents if intent.source in ("report:d_noise", "report:stable_osc")]
    if not intents:
        plan.summary = "没有可执行的调参依据：请提供症状描述或黑盒日志分析结果"
        plan.followup_questions = (diagnosis.followup_questions if diagnosis else []) or [
            "飞行中最明显的异常是什么？（发烫/回弹/抖动/不跟手…）",
            "能否提供一份黑盒日志？客观分析比体感描述更可靠"]
        return plan

    proposed, chosen = _apply_intents(baseline, intents, db)
    final, verdict = engine.check_changes(proposed, baseline, craft)

    changes: list[Change] = []
    for param, value in final.items():
        if param in baseline and str(baseline[param]) != str(value):
            intent = chosen.get(param)
            changes.append(Change(
                param, str(baseline[param]), str(value),
                intent.reason if intent else "", db.category(param)))

    plan.changes = changes
    plan.safety = verdict
    render_plan_commands(plan, current_config or {}, craft.firmware_version)
    plan.verification_steps = VERIFICATION_STEPS
    plan.followup_questions = (diagnosis.followup_questions if diagnosis else [])[:3]

    if verdict.verdict == "blocked":
        plan.summary = "方案被安全引擎拦截（blocked）：请先解决警告中的问题再调参"
    else:
        plan.summary = (
            f"基于{'症状 + ' if diagnosis and diagnosis.ok else ''}"
            f"{'黑盒分析' if report and report.ok else '现状'}生成 {len(changes)} 项调整，"
            f"已检查收录参数的值域和组合（{verdict.verdict}）。"
            + (f"其中 {len(verdict.clamps)} 项被自动限制在安全幅度内" if verdict.clamps else ""))
    return plan
