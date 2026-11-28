"""Blackbox log analysis pipeline.

Consumes a decoded :class:`~fpv_tune.core.decode.BlackboxLog` and produces an
:class:`~fpv_tune.core.models.AnalysisReport`:

- per-axis, per-throttle-band dominant oscillation peaks (gyro + D-term FFT)
- motor-noise vs PID-oscillation classification (peak frequency drift across
  throttle bands, eRPM correlation when available)
- D-term high-frequency noise ratio, gyro filter attenuation
- setpoint step response: overshoot %, bounce-back count, rise time
- per-axis tracking RMS error

The report is pure structure; :mod:`~fpv_tune.core.tuning_advisor` turns it
into parameter changes and the human-readable findings are in Chinese.
"""

from __future__ import annotations

import numpy as np

from .decode import AXES, BlackboxLog
from .models import (
    AnalysisReport,
    NoiseMetrics,
    OscillationPeak,
    StepResponse,
    TrackingMetrics,
)
from .spectrum import (
    band_energy_db,
    detect_steps,
    dominant_peaks,
    high_freq_ratio,
    rms_error,
    step_response_metrics,
)

# --- thresholds (tuned for 4.x 8k/2k logs; keep values testable) -------------
MIN_DURATION_S = 3.0
BAND_EDGES_US = (1200, 1550)      # low / mid / high throttle split (µs)
MIN_BAND_SAMPLES_S = 1.5          # each band needs at least this many seconds
PEAK_REPORT_DB = 6.0              # peak must exceed band floor by this much
NOISE_RATIO_BAD = 0.45            # D-term HF ratio above this = filtering too light
NOISE_RATIO_WARN = 0.25
OVERSHOOT_BAD_PCT = 25.0
OVERSHOOT_WARN_PCT = 10.0
BOUNCE_BAD = 1.0
TRACKING_BAD = 80.0               # deg/s RMS
DRIFT_RATIO_FOR_MOTOR_NOISE = 0.25 # peak freq drifts >25% across bands -> motor noise


def _throttle_bands(log: BlackboxLog) -> list[tuple[str, slice]]:
    """Use the longest contiguous run in each band for spectral analysis."""
    if not log.has_throttle:
        return [("full", slice(None))]
    thr = log.throttle
    lo, hi = BAND_EDGES_US
    bands = [
        ("low", thr < lo),
        ("mid", (thr >= lo) & (thr <= hi)),
        ("high", thr > hi),
    ]
    min_n = int((log.fs or 1000) * MIN_BAND_SAMPLES_S) if log.fs else 1500
    usable = []
    for name, mask in bands:
        edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
        starts, ends = edges[::2], edges[1::2]
        if len(starts):
            longest = int(np.argmax(ends - starts))
            start, end = starts[longest], ends[longest]
            if end - start >= min_n:
                usable.append((name, slice(start, end)))
    return usable or [("full", slice(None))]


def analyze(log: BlackboxLog, motor_poles: int | None = None) -> AnalysisReport:
    report = AnalysisReport()
    report.log_info = log.summary()

    if not log.gyro:
        report.ok = False
        report.message = "日志中没有陀螺仪数据（gyroADC），无法分析。请确认导出的是黑盒日志而非其他遥测数据"
        return report
    if log.fs is None or log.fs < 100:
        report.ok = False
        report.message = "采样率过低或时间间隔不稳定，请重新导出单段连续日志"
        return report
    if log.duration_s < MIN_DURATION_S:
        report.ok = False
        report.message = f"日志时长仅 {log.duration_s:.1f} 秒，太短无法可靠分析（至少需要 {MIN_DURATION_S:.0f} 秒飞行数据）"
        return report

    fs = log.fs
    bands = _throttle_bands(log)
    report.log_info["spectrum_bands"] = [name for name, _ in bands]

    # ------------------------------------------------------------------
    # oscillation peaks per axis per band
    # ------------------------------------------------------------------
    for axis in AXES:
        gyro = log.gyro.get(axis)
        if gyro is None:
            continue
        dterm = log.axis_d.get(axis) if log.has_dterm else None
        for band_name, mask in bands:
            seg_gyro = gyro[mask]
            for freq, mag in dominant_peaks(seg_gyro, fs, n=2):
                if mag >= PEAK_REPORT_DB:
                    report.oscillations.append(
                        OscillationPeak(axis, band_name, round(freq, 1), round(mag, 1), "gyro"))
            if dterm is not None:
                seg_d = dterm[mask]
                for freq, mag in dominant_peaks(seg_d, fs, n=1):
                    if mag >= PEAK_REPORT_DB and freq >= 50:
                        report.oscillations.append(
                            OscillationPeak(axis, band_name, round(freq, 1),
                                            round(mag, 1), "dterm"))

    # eRPM-locked axes first: the exact harmonic evidence supersedes the
    # drift heuristic for the same axis (avoids duplicate conclusions)
    locked_axes: set[str] = set()
    if log.erpm:
        from .erpm import analyse_harmonics, suggest_min_hz
        poles = log.meta.get("motor_poles") or motor_poles
        matches, harmonic_findings = analyse_harmonics(log, report.oscillations, poles, dict(bands))
        if matches:
            report.motor_harmonics = [m.to_dict() for m in matches]
            locked_axes = {m.axis for m in matches}
            report.findings.extend(harmonic_findings)
        min_hz_advice = suggest_min_hz(log, poles)
        if min_hz_advice:
            report.rpm_min_hz_advice = min_hz_advice
            if min_hz_advice.get("warning"):
                report.findings.append(min_hz_advice["warning"])

    _classify_oscillations(report, skip_axes=locked_axes)

    # ------------------------------------------------------------------
    # Exclude the candidate sweep from the swept axis's step analysis.
    # ------------------------------------------------------------------
    from .chirp import analyse_chirp, detect_chirp
    segment = detect_chirp(log)
    if segment is not None:
        report.chirp_analysis = analyse_chirp(log)
        report.findings.extend(report.chirp_analysis["findings"])

    # ------------------------------------------------------------------
    # noise metrics
    # ------------------------------------------------------------------
    noise = NoiseMetrics()
    for axis in AXES:
        d = log.axis_d.get(axis)
        if d is not None:
            ratio = high_freq_ratio(d, fs)
            if ratio is not None:
                noise.d_noise_ratio[axis] = round(ratio, 3)
        unfilt = log.gyro_unfilt.get(axis)
        filt = log.gyro.get(axis)
        if unfilt is not None and filt is not None:
            n = min(len(unfilt), len(filt))
            raw_db = band_energy_db(unfilt[:n], fs, (100.0, 500.0))
            filt_db = band_energy_db(filt[:n], fs, (100.0, 500.0))
            if raw_db is not None and filt_db is not None:
                noise.gyro_filter_atten_db[axis] = round(raw_db - filt_db, 1)
    report.noise = noise

    # ------------------------------------------------------------------
    # step response & tracking (skip windows covered by a chirp sweep)
    # ------------------------------------------------------------------
    chirp_window = None
    if segment is not None:
        chirp_window = (segment.start_s, segment.end_s)

    for axis in AXES:
        sp = log.setpoint.get(axis)
        gyro = log.gyro.get(axis)
        if sp is None or gyro is None:
            continue
        if chirp_window and axis == segment.axis:
            c0, c1 = int(chirp_window[0] * fs), int(chirp_window[1] * fs)
            sp = np.concatenate([sp[:c0], sp[c1:]])
            gyro = np.concatenate([gyro[:c0], gyro[c1:]])
        steps = detect_steps(sp, fs)
        if len(steps) >= 3:
            metrics = step_response_metrics(gyro, sp, fs, steps)
            report.step_response.append(StepResponse(
                axis, len(steps),
                metrics["overshoot_pct"], metrics["bounce_count"], metrics["rise_time_ms"]))
        if axis in ("roll", "pitch"):
            err = rms_error(sp, gyro)
            if err is not None:
                report.tracking.rms_error[axis] = err

    _build_findings(report)
    report.summary = _headline(report)
    return report


def _headline(report: AnalysisReport) -> str:
    """One-line headline so agents can triage without scanning the full report."""
    if not report.ok:
        return f"无法分析：{report.message}"
    duration = report.log_info.get("duration_s", "?")
    if not report.findings:
        return f"{duration}s 日志，未发现明显异常"
    head = report.findings[0]
    return f"{duration}s 日志，{len(report.findings)} 项发现；首要：{head}"


def _classify_oscillations(report: AnalysisReport, skip_axes: set[str] | None = None) -> None:
    """Annotate findings: constant-frequency peaks are PID/airframe
    oscillations; peaks whose frequency drifts with throttle follow the
    motor noise floor. Axes with eRPM-locked harmonics are skipped here -
    the exact evidence already reported supersedes the drift heuristic."""
    skip_axes = skip_axes or set()
    by_axis: dict[str, dict[str, list[OscillationPeak]]] = {}
    for peak in report.oscillations:
        if peak.source == "gyro":
            by_axis.setdefault(peak.axis, {}).setdefault(peak.throttle_band, []).append(peak)

    for axis, band_peaks in by_axis.items():
        freqs = {band: peaks[0].freq_hz for band, peaks in band_peaks.items()
                 if peaks and band != "full"}
        if len(freqs) >= 2:
            values = list(freqs.values())
            spread = (max(values) - min(values)) / max(values)
            if spread > DRIFT_RATIO_FOR_MOTOR_NOISE:
                # eRPM locking already gave the exact verdict for this axis;
                # the drift heuristic would just duplicate it
                if axis not in skip_axes:
                    report.findings.append(
                        f"{axis} 轴峰值频率随油门从 {min(values):.0f}Hz 漂移到 {max(values):.0f}Hz，"
                        "符合电机噪声特征，建议结合电机转速和机械检查确认")
            else:
                strong = max(values)
                report.findings.append(
                    f"{axis} 轴在 {strong:.0f}Hz 附近存在稳定振荡（PID 或机架共振特征）")


def _build_findings(report: AnalysisReport) -> None:
    # D-term noise pressure
    worst_ratio = max(report.noise.d_noise_ratio.values(), default=0.0)
    if worst_ratio >= NOISE_RATIO_BAD:
        report.findings.append(
            f"D 项高频噪声占比过高（最差轴 {worst_ratio:.0%} ≥ {NOISE_RATIO_BAD:.0%}）："
            "建议先检查机械振动与滤波，结合电机温度评估")
    elif worst_ratio >= NOISE_RATIO_WARN:
        report.findings.append(
            f"D 项高频噪声占比偏高（{worst_ratio:.0%}）：如果电机温度偏高，考虑加重滤波")

    # gyro filter sanity
    for axis, atten in report.noise.gyro_filter_atten_db.items():
        if atten < 3.0:
            report.findings.append(
                f"{axis} 轴陀螺仪滤波衰减仅 {atten:.1f}dB（100-500Hz 频段），滤波接近透明，"
                "若日志噪声大请先恢复滤波再谈调 PID")

    # step response
    for sr in report.step_response:
        if sr.overshoot_pct is None:
            continue
        if sr.overshoot_pct >= OVERSHOOT_BAD_PCT:
            report.findings.append(
                f"{sr.axis} 轴阶跃平均过冲 {sr.overshoot_pct:.0f}%（严重）"
                + (f"，平均回弹 {sr.bounce_count:.1f} 次" if sr.bounce_count else "")
                + "：D 不足或 P/前馈过强的典型表现")
        elif sr.overshoot_pct >= OVERSHOOT_WARN_PCT:
            report.findings.append(f"{sr.axis} 轴阶跃平均过冲 {sr.overshoot_pct:.0f}%（轻微）")

    # throttle-dependent oscillation -> TPA hint
    gyro_bands = {p.throttle_band for p in report.oscillations if p.source == "gyro"}
    if gyro_bands == {"high"} and {"low", "mid", "high"} <= set(report.log_info["spectrum_bands"]):
        report.findings.append(
            "陀螺仪峰只出现在高油门段，需结合电机转速和 TPA 配置排查")

    # tracking
    for axis, err in report.tracking.rms_error.items():
        if err >= TRACKING_BAD:
            report.findings.append(
                f"{axis} 轴跟踪误差 RMS {err:.0f}°/s，需结合动作强度和阶跃过冲复核")

    if not report.findings:
        report.findings.append(
            "已测指标未触发异常阈值，可结合日志字段覆盖和实际飞行症状复核")
