"""Motor-speed (eRPM) harmonic analysis.

When a log carries the 4.5+ ``eRPM[n]`` columns (bidirectional DShot), an
oscillation peak whose frequency tracks motor speed is *motor noise*, and the
ratio peak/eRPM identifies its harmonic order. That upgrades the "drifting
peak = motor noise" heuristic to an exact, actionable statement:

- order 1-3 with RPM filtering OFF  -> enable rpm_filter (it tracks exactly these)
- order n with RPM filtering ON     -> raise harmonics/Q or check bidirectional DShot
- rpm_filter_min_hz must stay below the idle-segment fundamental or the notch
  misses the noise exactly when the quad is slowest (7-inch and heavy builds)

Units: the blackbox ``eRPM`` field is the bidirectional-DShot telemetry value;
fundamental frequency Hz = field * 100 / polePairs / 60 (matches
Blackbox Explorer's RPM display conversion). When ``motor_poles`` is unknown
we fall back to ratio-locking only (still distinguishes motor noise from PID
oscillation; the order stays unattributed).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

MIN_ERPM_SAMPLES = 500
RATIO_CV_MAX = 0.15          # coefficient of variation below which a peak is "locked" to motor speed
IDLE_PERCENTILE = 5          # idle segment = slowest 5% of eRPM
MIN_HZ_SAFETY_FACTOR = 1.25  # keep the notch floor below idle fundamental with headroom


@dataclass
class HarmonicMatch:
    axis: str
    throttle_band: str
    peak_hz: float
    mean_erpm: float
    ratio: float | None        # peak_hz / fundamental_hz; unknown without motor poles
    locked: bool               # ratio consistent across samples/bands

    def to_dict(self) -> dict:
        return {
            "axis": self.axis, "throttle_band": self.throttle_band,
            "peak_hz": self.peak_hz, "mean_erpm": self.mean_erpm,
            "harmonic_order": round(self.ratio, 2) if self.ratio else None,
            "locked_to_motor_speed": self.locked,
        }


def fundamental_hz(erpm_field: np.ndarray | float, motor_poles: int) -> np.ndarray | float:
    """Motor-noise fundamental frequency (Hz) from the blackbox eRPM field."""
    return np.asarray(erpm_field, dtype=float) * 100.0 / (motor_poles / 2.0) / 60.0


def mean_erpm_series(log) -> np.ndarray | None:
    """Average eRPM across motors -> one series aligned with the log timeline."""
    if not log.erpm:
        return None
    series = [arr for arr in log.erpm.values() if arr is not None and len(arr) > 0]
    if not series:
        return None
    n = min(len(s) for s in series)
    if n < MIN_ERPM_SAMPLES:
        return None
    return np.mean([s[:n] for s in series], axis=0)


def _valid_poles(poles: int | None) -> bool:
    return isinstance(poles, int) and poles >= 2 and poles % 2 == 0


def analyse_harmonics(log, peaks: list, motor_poles: int | None = None,
                      segments: dict[str, slice] | None = None) -> tuple[list[HarmonicMatch], list[str]]:
    """Classify oscillation peaks against motor speed.

    Locking is decided PER AXIS across throttle bands: the peak-to-fundamental
    ratio (harmonic order) must be consistent across bands (CV <= RATIO_CV_MAX).
    A constant-frequency PID oscillation has a *constant* peak but changing
    eRPM, so its order drifts. Require measured speed and peak variation
    across at least two bands before reporting a lock.
    """
    erpm = mean_erpm_series(log)
    if erpm is None:
        return [], []
    known_poles = _valid_poles(motor_poles)
    band_erpm = {}
    for band in ("low", "mid", "high"):
        if segments is None:
            band_erpm[band] = _band_erpm(log, erpm, band)
        elif band in segments:
            speeds = erpm[segments[band]]
            speeds = speeds[np.isfinite(speeds) & (speeds > 0)]
            if len(speeds) >= MIN_ERPM_SAMPLES // 4:
                band_erpm[band] = float(np.median(speeds))

    by_axis_band: dict[str, dict[str, list]] = {}
    for peak in peaks:
        if peak.source != "gyro":
            continue
        local = band_erpm.get(peak.throttle_band)
        if local is None or local <= 0:
            continue
        f0 = float(fundamental_hz(local, motor_poles)) if known_poles else local
        if f0 <= 0:
            continue
        by_axis_band.setdefault(peak.axis, {}).setdefault(peak.throttle_band, []).append(
            (peak, float(local), peak.freq_hz / f0))

    matches: list[HarmonicMatch] = []
    findings: list[str] = []
    for axis, bands in by_axis_band.items():
        # build frequency TRAJECTORIES: rank-k peak of each band pairs with
        # rank-k of the other bands, so a constant PID oscillation (rank 1) and
        # a drifting motor tone (rank 2) are judged separately
        max_rank = max(len(v) for v in bands.values())
        for rank in range(max_rank):
            entries = []
            for band_name in ("low", "mid", "high"):
                band_entries = bands.get(band_name, [])
                if len(band_entries) > rank:
                    entries.append(band_entries[rank])
            if len(entries) < 2:
                continue
            frequencies = [p.freq_hz for p, _, _ in entries]
            speeds = [speed for _, speed, _ in entries]
            if min(speeds) / max(speeds) > 0.8 or min(frequencies) / max(frequencies) > 0.85:
                continue
            orders = np.array([o for _, _, o in entries], dtype=float)
            cv = float(np.std(orders) / np.mean(orders)) if np.mean(orders) else 1.0
            if cv > RATIO_CV_MAX:
                continue                   # constant-frequency PID/airframe oscillation
            mean_order = float(np.mean(orders))
            near_integer = abs(mean_order - round(mean_order)) <= 0.25
            for peak, local, order in entries:
                matches.append(HarmonicMatch(axis, peak.throttle_band, peak.freq_hz, local,
                                             order if known_poles else None, True))
            order_desc = ("电机极数未知，无法确定阶次" if not known_poles else
                          f"约 {mean_order:.1f} 阶谐波" if near_integer
                          else f"非整数阶（~{mean_order:.1f}，分数谐波/叶片通过频率特征）")
            freq_range = f"{min(p.freq_hz for p, _, _ in entries):.0f}-" \
                         f"{max(p.freq_hz for p, _, _ in entries):.0f}Hz"
            findings.append(
                f"{axis} 轴 {freq_range} 峰值与电机转速锁定（{order_desc}），与电机噪声相符")
    return matches, findings


def _band_erpm(log, erpm: np.ndarray, band: str) -> float | None:
    """Median eRPM within a throttle band ('low'/'mid'/'high'); full-log median otherwise."""
    if band in ("low", "mid", "high") and log.has_throttle:
        n = min(len(erpm), len(log.throttle))
        thr = log.throttle[:n]
        e = erpm[:n]
        lo, hi = 1200.0, 1550.0
        mask = ((e != 0) & (thr < lo) if band == "low" else
                (e != 0) & (thr >= lo) & (thr <= hi) if band == "mid" else
                (e != 0) & (thr > hi))
        if int(mask.sum()) >= MIN_ERPM_SAMPLES // 4:
            return float(np.median(e[mask]))
    return None


def suggest_min_hz(log, motor_poles: int | None = None,
                   current_min_hz: float | None = None) -> dict | None:
    """Recommend rpm_filter_min_hz from the log's idle motor speed.

    The notch must stay below the idle fundamental or low-speed noise passes
    unfiltered (typical on 7-inch/heavy builds with low idle RPM).
    """
    erpm = mean_erpm_series(log)
    if erpm is None or not _valid_poles(motor_poles) or not log.has_throttle:
        return None
    n = min(len(erpm), len(log.throttle))
    e = erpm[:n][(erpm[:n] > 0) & (log.throttle[:n] < 1200)]
    if len(e) < MIN_ERPM_SAMPLES // 2:
        return None
    idle_erpm = float(np.percentile(e, IDLE_PERCENTILE))
    idle_f0 = float(fundamental_hz(idle_erpm, motor_poles))
    if not np.isfinite(idle_f0) or idle_f0 <= 50:
        return None
    # the notch floor must sit BELOW the idle fundamental (with headroom) or the
    # 1st-harmonic noise at idle escapes the filter
    suggested = max(50.0, min(200.0, round(idle_f0 / MIN_HZ_SAFETY_FACTOR, -1)))
    result = {
        "idle_fundamental_hz": round(idle_f0, 1),
        "suggested_rpm_filter_min_hz": suggested,
        "reason": (f"日志低油门基频估算约 {idle_f0:.0f}Hz，"
                   f"rpm_filter_min_hz 应低于该值（留 25% 余量），否则低速段噪声不被陷波覆盖"),
        "motor_poles": motor_poles,
    }
    if current_min_hz is not None and current_min_hz > 0:
        if current_min_hz > suggested:
            result["warning"] = (
                f"当前 rpm_filter_min_hz = {current_min_hz:.0f} 高于建议值 {suggested:.0f}："
                "怠速/低速时 1 阶噪声会漏过滤波（大桨低怠速机型常见）")
        else:
            result["status"] = "当前设置已覆盖怠速基频，无需调整"
    return result
