"""Estimate the closed-loop response of a candidate frequency sweep."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .spectrum import dominant_peaks

WINDOW_S = 0.4
MIN_SWEEP_WINDOWS = 5          # >= 2 s of monotonic sweep
MIN_WINDOW_HZ = 15.0           # ignore DC-ish windows
MIN_AMP = 40.0                 # deg/s rms per window to count as driven
RESONANCE_GAIN = 2.0           # gain vs median that counts as a resonance peak


@dataclass
class ChirpSegment:
    axis: str
    start_s: float
    end_s: float

    def to_dict(self) -> dict:
        return {"axis": self.axis, "start_s": round(self.start_s, 2),
                "end_s": round(self.end_s, 2)}


@dataclass
class ResonancePeak:
    freq_hz: float
    gain: float
    advisory: str

    def to_dict(self) -> dict:
        return {"freq_hz": round(self.freq_hz, 1), "gain": round(self.gain, 2),
                "advisory": self.advisory}


def _window_stats(x: np.ndarray, fs: float) -> tuple[float | None, float]:
    """(dominant frequency, rms amplitude) of one window."""
    peaks = dominant_peaks(x, fs, n=1, min_hz=MIN_WINDOW_HZ, max_hz=400.0)
    freq = peaks[0][0] if peaks else None
    return freq, float(np.sqrt(np.mean(x ** 2)))


def detect_chirp(log) -> ChirpSegment | None:
    """Find a sweep segment on any axis (roll/pitch)."""
    fs = log.fs
    if not fs or not log.setpoint:
        return None
    for axis in ("roll", "pitch"):
        sp = log.setpoint.get(axis)
        if sp is None or len(sp) < int(fs * 3):
            continue
        n_win = int(WINDOW_S * fs)
        freqs: list[float | None] = []
        for start in range(0, len(sp) - n_win, n_win):
            f, a = _window_stats(sp[start:start + n_win], fs)
            freqs.append(f if (f and a >= MIN_AMP) else None)

        # longest run of consecutive windows with strictly (mostly) increasing freq
        best_run: list[int] = []
        run: list[int] = []
        for i in range(len(freqs)):
            if freqs[i] is None:
                run = []
                continue
            if run and freqs[i] is not None and freqs[run[-1]] is not None \
                    and freqs[i] > freqs[run[-1]]:
                run.append(i)
            else:
                run = [i]
            if len(run) > len(best_run):
                best_run = list(run)
        if len(best_run) >= MIN_SWEEP_WINDOWS:
            start_idx = best_run[0] * n_win
            end_idx = (best_run[-1] + 1) * n_win
            return ChirpSegment(axis, start_idx / fs, end_idx / fs)
    return None


def frequency_response(log, segment: ChirpSegment) -> list[dict]:
    """Per-window (freq, gain) points across the chirp segment."""
    fs = log.fs
    sp = log.setpoint.get(segment.axis)
    gyro = log.gyro.get(segment.axis)
    if sp is None or gyro is None:
        return []
    i0, i1 = round(segment.start_s * fs), round(segment.end_s * fs)
    n_win = int(WINDOW_S * fs)
    taper = np.hanning(n_win)
    freqs = np.fft.rfftfreq(n_win, 1 / fs)
    bins = np.flatnonzero((freqs >= MIN_WINDOW_HZ) & (freqs <= 400))
    if not len(bins):
        return []
    points: list[dict] = []
    for start in range(i0, min(i1, len(sp), len(gyro)) - n_win + 1, n_win):
        seg_sp = sp[start:start + n_win]
        seg_gy = gyro[start:start + n_win]
        sp_amp = np.abs(np.fft.rfft((seg_sp - np.mean(seg_sp)) * taper))
        gyro_amp = np.abs(np.fft.rfft((seg_gy - np.mean(seg_gy)) * taper))
        index = bins[np.argmax(sp_amp[bins])]
        if sp_amp[index] > 1e-9:
            points.append({"freq_hz": round(float(freqs[index]), 1),
                           "gain": round(float(gyro_amp[index] / sp_amp[index]), 2)})
    return points


def resonance_peaks(points: list[dict]) -> list[ResonancePeak]:
    """Peaks where local gain stands out against the median response."""
    if len(points) < 4:
        return []
    gains = np.array([p["gain"] for p in points], dtype=float)
    median = float(np.median(gains))
    threshold = max(RESONANCE_GAIN * median, median + 0.8)
    peaks: list[ResonancePeak] = []
    for i, point in enumerate(points):
        if point["gain"] >= threshold:
            # local maximum: bigger than neighbours
            left = points[i - 1]["gain"] if i > 0 else point["gain"]
            right = points[i + 1]["gain"] if i + 1 < len(points) else point["gain"]
            if point["gain"] >= left and point["gain"] >= right:
                freq = point["freq_hz"]
                if freq < 100:
                    advisory = "低频增益偏高，先检查机架，再与常规飞行日志交叉验证"
                else:
                    advisory = "核对该频段是否也在常规飞行中重复出现，再检查滤波覆盖"
                peaks.append(ResonancePeak(freq, point["gain"], advisory))
    # dedupe nearby frequencies (within 10 Hz), keep the strongest
    peaks.sort(key=lambda p: -p.gain)
    kept: list[ResonancePeak] = []
    for p in peaks:
        if not any(abs(p.freq_hz - k.freq_hz) <= 10 for k in kept):
            kept.append(p)
    return kept[:3]


def analyse_chirp(log) -> dict:
    """Full chirp pipeline: detect -> frequency response -> resonance advice."""
    segment = detect_chirp(log)
    if segment is None:
        return {"detected": False,
                "message": "未检测到扫频（chirp）候选段。普通打杆日志可查看阶跃响应"}
    points = frequency_response(log, segment)
    peaks = resonance_peaks(points)
    findings = [f"检测到 {segment.axis} 轴扫频候选段 {segment.start_s:.1f}-{segment.end_s:.1f}s"]
    for peak in peaks:
        findings.append(f"{segment.axis} 轴在 {peak.freq_hz:.0f}Hz 存在谐振"
                        f"（增益约 {peak.gain:.1f} 倍）：{peak.advisory}")
    if not peaks:
        findings.append("在该扫频候选段中未检出超过阈值的增益峰")
    return {
        "detected": True,
        "segment": segment.to_dict(),
        "frequency_response": points,
        "resonances": [p.to_dict() for p in peaks],
        "findings": findings,
    }
