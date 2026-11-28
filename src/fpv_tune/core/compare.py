"""Before/after blackbox comparison: did the tuning step actually help?

Pairs the structured results of two AnalysisReports (same craft, flown with
the same manoeuvres ideally) and quantifies the deltas:

- gyro oscillation magnitude per (axis, throttle band), in dB
- step-response overshoot / bounce per axis
- D-term HF noise ratio per axis
- tracking RMS per axis

Verdict: improved | regressed | mixed | unchanged | inconclusive, plus a next-step
recommendation in the same spirit as the tuning loop (iterate, hold, roll
back).
"""

from __future__ import annotations

from .models import AnalysisReport

# deltas at/over these thresholds count as meaningful changes
OSC_DELTA_DB = 3.0
OVERSHOOT_DELTA_PCT = 8.0
NOISE_DELTA = 0.10
TRACKING_DELTA = 15.0


def _strongest_osc(report: AnalysisReport) -> dict[tuple[str, str], float]:
    best: dict[tuple[str, str], float] = {}
    for peak in report.oscillations:
        if peak.source != "gyro":
            continue
        key = (peak.axis, peak.throttle_band)
        if key not in best or peak.magnitude > best[key]:
            best[key] = peak.magnitude
    return best


def _step(report: AnalysisReport, axis: str):
    for sr in report.step_response:
        if sr.axis == axis:
            return sr
    return None


def compare_reports(before: AnalysisReport, after: AnalysisReport) -> dict:
    result: dict = {"ok": True, "verdict": "unchanged", "deltas": {}, "findings": [],
                    "next_step": ""}
    if not before.ok or not after.ok:
        result["ok"] = False
        result["message"] = ("两份日志中至少一份无法分析："
                             + f"before={before.message or 'OK'}; after={after.message or 'OK'}")
        return result

    b_rate = before.log_info.get("sample_rate_hz")
    a_rate = after.log_info.get("sample_rate_hz")
    b_fw, a_fw = (r.log_info.get("firmware") for r in (before, after))
    if (b_rate and a_rate and abs(a_rate - b_rate) / max(a_rate, b_rate) > 0.05) or (
            b_fw and a_fw and b_fw != a_fw):
        result.update(verdict="inconclusive",
                      findings=["日志采样率或固件不一致，无法可靠判断这次调参的效果"],
                      next_step="请在同一架飞机上，以相同固件、采样率和飞行动作重新录制")
        return result

    improvements: list[str] = []
    regressions: list[str] = []

    # --- oscillation magnitude per (axis, band) -----------------------------
    before_osc = _strongest_osc(before)
    after_osc = _strongest_osc(after)
    axes = set(before.log_info.get("gyro_axes", [])) & set(after.log_info.get("gyro_axes", []))
    bands = set(before.log_info.get("spectrum_bands", [])) & set(after.log_info.get("spectrum_bands", []))
    common_coverage = {(axis, band) for axis in axes for band in bands}
    osc_deltas: dict[str, float] = {}
    for key in sorted(set(before_osc) & set(after_osc)):
        axis, band = key
        delta = round(after_osc[key] - before_osc[key], 1)
        osc_deltas[f"{axis}/{band}"] = delta
        if delta <= -OSC_DELTA_DB:
            improvements.append(f"{axis} 轴（{band} 油门段）振荡强度下降 {-delta:.1f}dB")
        elif delta >= OSC_DELTA_DB:
            regressions.append(f"{axis} 轴（{band} 油门段）振荡强度上升 {delta:.1f}dB")
    appeared = set(after_osc) - set(before_osc)
    for axis, band in sorted(appeared & common_coverage):
        regressions.append(f"{axis} 轴（{band} 油门段）检出新增频谱峰")
    vanished = set(before_osc) - set(after_osc)
    for axis, band in sorted(vanished & common_coverage):
        improvements.append(f"{axis} 轴（{band} 油门段）原有频谱峰低于检出阈值")
    result["deltas"]["oscillation_db"] = osc_deltas

    # --- step response -------------------------------------------------------
    overshoot: dict[str, float] = {}
    for axis in ("roll", "pitch"):
        b, a = _step(before, axis), _step(after, axis)
        if b and a and b.overshoot_pct is not None and a.overshoot_pct is not None:
            delta = round(a.overshoot_pct - b.overshoot_pct, 1)
            overshoot[axis] = delta
            if delta <= -OVERSHOOT_DELTA_PCT:
                improvements.append(f"{axis} 轴阶跃过冲 {b.overshoot_pct:.0f}%→{a.overshoot_pct:.0f}%")
            elif delta >= OVERSHOOT_DELTA_PCT:
                regressions.append(f"{axis} 轴阶跃过冲 {b.overshoot_pct:.0f}%→{a.overshoot_pct:.0f}%")
    result["deltas"]["overshoot_pct"] = overshoot

    # --- D-term noise --------------------------------------------------------
    noise: dict[str, float] = {}
    for axis in ("roll", "pitch", "yaw"):
        b = before.noise.d_noise_ratio.get(axis)
        a = after.noise.d_noise_ratio.get(axis)
        if b is not None and a is not None:
            delta = round(a - b, 3)
            noise[axis] = delta
            if delta <= -NOISE_DELTA:
                improvements.append(f"{axis} 轴 D 项高频能量占比 {b:.0%}→{a:.0%}")
            elif delta >= NOISE_DELTA:
                regressions.append(_noise_regression_msg(axis, b, a))
    result["deltas"]["d_noise_ratio"] = noise

    # --- tracking ------------------------------------------------------------
    tracking: dict[str, float] = {}
    for axis in ("roll", "pitch"):
        b = before.tracking.rms_error.get(axis)
        a = after.tracking.rms_error.get(axis)
        if b is not None and a is not None:
            delta = round(a - b, 1)
            tracking[axis] = delta
            if delta <= -TRACKING_DELTA:
                improvements.append(f"{axis} 轴跟踪误差 {b:.0f}→{a:.0f}°/s")
            elif delta >= TRACKING_DELTA:
                regressions.append(f"{axis} 轴跟踪误差 {b:.0f}→{a:.0f}°/s（响应变软）")
    result["deltas"]["tracking_rms"] = tracking

    # --- verdict -------------------------------------------------------------
    if improvements and not regressions:
        result["verdict"] = "improved"
    elif regressions and not improvements:
        result["verdict"] = "regressed"
    elif improvements and regressions:
        result["verdict"] = "mixed"
    elif not common_coverage and not any(result["deltas"].values()):
        result["verdict"] = "inconclusive"
    else:
        result["verdict"] = "unchanged"

    findings = []
    if improvements:
        findings.append("改善：" + "；".join(improvements))
    if regressions:
        findings.append("恶化：" + "；".join(regressions))
    if result["verdict"] == "inconclusive":
        findings.append("两份日志缺少共同的油门段、陀螺仪轴或可对比的响应指标")
    elif not findings:
        findings.append("两次日志的关键指标没有显著变化（阈值：振荡 3dB / 过冲 8pp / 噪声 10pp）")
    result["findings"] = findings

    next_steps = {
        "improved": "方向正确：症状若未完全消除，可按同一调整方向再来一轮（同样受安全幅度限制）；症状已消除就停手",
        "regressed": "若飞行条件可比且症状加重，回退到上一配置后复测",
        "mixed": "指标有升有降。复跑相同动作，必要时回到上一配置，再单独验证有争议的改动",
        "unchanged": "指标无变化：确认调整是否真的写入了飞控（diff 复查），并确认两次日志的飞行科目可比",
        "inconclusive": "在相同设置下重录两次包含同类动作、相似油门覆盖与相同日志字段的飞行",
    }
    result["next_step"] = next_steps[result["verdict"]]
    return result


def _noise_regression_msg(axis: str, before: float, after: float) -> str:
    return f"{axis} 轴 D 项高频能量占比 {before:.0%}→{after:.0%}，结合电机温度复核"
