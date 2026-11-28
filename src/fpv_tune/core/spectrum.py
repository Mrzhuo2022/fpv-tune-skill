"""Signal-analysis helpers (numpy only, no IO)."""

from __future__ import annotations

import numpy as np

PEAK_MIN_HZ = 20.0
PEAK_MAX_HZ = 500.0


def ensure_fs(time_s: np.ndarray) -> float | None:
    """Estimate sample rate from a time vector; None if unusable."""
    if time_s is None or len(time_s) < 10:
        return None
    dt = np.diff(time_s)
    if not np.isfinite(dt).all() or np.any(dt <= 0):
        return None
    med = float(np.median(dt))
    if np.max(dt) > med * 4 or np.mean(np.abs(dt - med) > med * 0.25) > 0.05:
        return None
    return 1.0 / med


def welch_psd(x: np.ndarray, fs: float, nfft: int = 2048) -> tuple[np.ndarray, np.ndarray]:
    """Simple Welch PSD (Hann window, 50% overlap, segment = nfft)."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    if len(x) < nfft:
        nfft = max(64, 1 << int(np.log2(max(32, len(x)))))
    step = nfft // 2
    window = np.hanning(nfft)
    scale = fs * (window ** 2).sum()
    acc = None
    count = 0
    for start in range(0, len(x) - nfft + 1, step):
        seg = (x[start:start + nfft] - np.mean(x[start:start + nfft])) * window
        psd = (np.abs(np.fft.rfft(seg)) ** 2) / scale
        acc = psd if acc is None else acc + psd
        count += 1
    if acc is None:
        return np.array([]), np.array([])
    freqs = np.fft.rfftfreq(nfft, d=1.0 / fs)
    return freqs, acc / max(count, 1)


def dominant_peaks(
    x: np.ndarray,
    fs: float,
    n: int = 3,
    min_hz: float = PEAK_MIN_HZ,
    max_hz: float = PEAK_MAX_HZ,
) -> list[tuple[float, float]]:
    """Return up to ``n`` (freq_hz, magnitude) local maxima, strongest first.

    Magnitude is log-scaled PSD, relative to the median in-band power.
    """
    freqs, psd = welch_psd(x, fs)
    if len(freqs) == 0:
        return []
    band = (freqs >= min_hz) & (freqs <= max_hz)
    if not band.any():
        return []
    bf, bp = freqs[band], psd[band]
    log_psd = 10 * np.log10(bp + 1e-12)
    floor = np.median(log_psd)
    peaks: list[tuple[float, float]] = []
    for i in range(1, len(bf) - 1):
        if log_psd[i] > log_psd[i - 1] and log_psd[i] >= log_psd[i + 1]:
            # prominence against immediate neighbourhood (±5 bins)
            lo = max(0, i - 5)
            hi = min(len(bf), i + 6)
            prominence = log_psd[i] - max(np.min(log_psd[lo:i]), np.min(log_psd[i + 1:hi]))
            if prominence > 3.0:  # >3 dB above neighbours
                peaks.append((float(bf[i]), float(log_psd[i] - floor)))
    peaks.sort(key=lambda p: p[1], reverse=True)
    return peaks[:n]


def high_freq_ratio(x: np.ndarray, fs: float, cutoff_hz: float = 150.0) -> float | None:
    """Fraction of total signal energy above ``cutoff_hz`` (0..1)."""
    freqs, psd = welch_psd(x, fs)
    if len(freqs) == 0 or freqs[-1] <= cutoff_hz:
        return None
    total = psd.sum()
    if total <= 0:
        return None
    hi = psd[freqs >= cutoff_hz].sum()
    return float(hi / total)


def band_energy_db(x: np.ndarray, fs: float, band: tuple[float, float]) -> float | None:
    """Log-scale energy inside a frequency band (for filter attenuation compare)."""
    freqs, psd = welch_psd(x, fs)
    if len(freqs) == 0 or freqs[-1] < band[1]:
        return None
    mask = (freqs >= band[0]) & (freqs <= band[1])
    energy = psd[mask].sum()
    return float(10 * np.log10(energy + 1e-12))


def detect_steps(
    setpoint: np.ndarray,
    fs: float,
    min_amplitude: float = 150.0,
    window_s: float = 0.1,
    min_gap_s: float = 0.3,
) -> list[tuple[int, float]]:
    """Detect stick-bang steps -> [(center_index, signed_amplitude), ...].

    A step is where the mean of the ``window_s`` after a point differs from
    the mean before it by at least ``min_amplitude`` (deg/s). Real stick
    inputs ramp over tens of milliseconds, so instantaneous sample deltas
    never reach the threshold - windowed means are required. Each coarse
    trigger is refined to the local maximum of the windowed delta so the
    reported centre sits on the transition and the amplitude is the full
    before/after difference.
    """
    setpoint = np.asarray(setpoint, dtype=float)
    n = len(setpoint)
    w = max(2, int(window_s * fs))
    if n < 2 * w:
        return []
    cum = np.concatenate(([0.0], np.cumsum(setpoint)))

    def windowed_delta(i: int) -> float:
        return (cum[i + w] - cum[i]) / w - (cum[i] - cum[i - w]) / w

    steps: list[tuple[int, float]] = []
    i = w
    stride = max(1, w // 4)
    fine = max(1, w // 20)
    last = -float(min_gap_s * fs) * 10
    while i + w < n:
        if abs(windowed_delta(i)) >= min_amplitude and (i - last) >= min_gap_s * fs:
            centre, best = i, windowed_delta(i)
            for j in range(max(w, i - w), min(n - w, i + w), fine):
                candidate = windowed_delta(j)
                if abs(candidate) > abs(best):
                    centre, best = j, candidate
            steps.append((centre, float(best)))
            last = centre
            i = centre + int(min_gap_s * fs)
        else:
            i += stride
    return steps


def step_response_metrics(
    gyro: np.ndarray,
    setpoint: np.ndarray,
    fs: float,
    steps: list[tuple[int, float]],
    settle_s: float = 0.35,
    window_s: float = 0.1,
    bounce_hysteresis: float = 0.12,
) -> dict[str, float | None]:
    """Average overshoot / bounce-back / rise-time across detected steps.

    The step amplitude is re-estimated from the *flat* parts of the setpoint
    just before/after the transition (outer halves of the window), which is
    far more accurate than the raw detection delta that includes the ramp.
    Bounce-back counting uses hysteresis so steady-state ripple around the
    target (noise/oscillation) is not counted as bounces.
    """
    overshoots: list[float] = []
    bounces: list[float] = []
    rise_times: list[float] = []
    settle_n = int(settle_s * fs)
    w = max(2, int(window_s * fs))
    pre = max(2, w // 8)   # analysed segment starts this much before the centre

    for idx, _raw_amp in steps:
        lo, hi = max(0, idx - w), min(len(gyro), idx + settle_n)
        if hi - lo < settle_n // 2 or idx - w < 0 or idx + w >= len(setpoint):
            continue
        sp_before = float(np.mean(setpoint[idx - w: idx - w // 2]))
        sp_after = float(np.mean(setpoint[idx + w // 2: idx + w]))
        amplitude = sp_after - sp_before
        if abs(amplitude) < 1e-6:
            continue
        base = float(np.mean(gyro[lo:idx])) if idx > lo else float(gyro[lo])
        # direction-normalised response: 0 = pre-step, 1 = target, >1 = overshoot
        direction = 1.0 if amplitude > 0 else -1.0
        scale = abs(amplitude)

        seg = gyro[max(lo, idx - pre):hi]
        rel = (seg - base) / scale * direction

        peak = float(np.max(rel))
        overshoots.append(max(0.0, peak - 1.0) * 100.0)

        # bounces: distinct excursions beyond target+hysteresis after the main peak
        over = rel > 1.0 + bounce_hysteresis
        segments = 0
        inside = False
        for flag in over:
            if flag and not inside:
                segments += 1
                inside = True
            elif not flag:
                inside = False
        bounces.append(float(max(0, segments - 1)))

        hit10 = np.where(rel >= 0.1)[0]
        hit90 = np.where(rel >= 0.9)[0]
        if len(hit10) and len(hit90) and hit90[0] > hit10[0]:
            rise_times.append((hit90[0] - hit10[0]) / fs * 1000.0)

    def _avg(values: list[float]) -> float | None:
        return float(round(np.mean(values), 1)) if values else None

    return {
        "overshoot_pct": _avg(overshoots),
        "bounce_count": _avg(bounces),
        "rise_time_ms": _avg(rise_times),
    }


def rms_error(a: np.ndarray, b: np.ndarray) -> float | None:
    if a is None or b is None:
        return None
    n = min(len(a), len(b))
    if n == 0:
        return None
    diff = np.asarray(a[:n], float) - np.asarray(b[:n], float)
    return float(round(np.sqrt(np.mean(diff ** 2)), 1))
