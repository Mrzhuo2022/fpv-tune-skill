"""Generate a synthetic Betaflight blackbox CSV for testing and demos.

Known ground truth embedded in the signal:
- roll: constant 80 Hz PID-style oscillation (all throttle bands)
- pitch: motor-noise tone that drifts 120 -> 150 -> 180 Hz across low/mid/high
  throttle, engineered as EXACTLY the 2nd harmonic of motor speed
  (mechRPM/60 * 2), so eRPM harmonic analysis must lock onto it as order 2
- roll: second-order step response with ~31% overshoot from a 2 s square wave
- axisD dominated by >150 Hz content (D-term noise ratio ~0.5)
- gyroUnfilt carries extra HF noise so filter attenuation is measurable
- eRPM[0..3]: bidirectional-DShot motor eRPM per throttle band
  (216/270/324 -> mechRPM 3600/4500/5400 with poles=12, field = RPM*polePairs/100)
- with --chirp: the last 6 s replace stick input with a 20->250 Hz sweep and a
  planted 3x resonance at 150 Hz in the gyro response

Run: python scripts/generate_synth_log.py output.csv [--chirp] [--osc-scale F] ...
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

FS = 2000.0
DURATION_S = 21.0
MOTOR_POLES = 12
POLE_PAIRS = MOTOR_POLES // 2

# mechRPM per throttle band; pitch tone = 2nd harmonic of mech frequency
BAND_MECH_RPM = [3600.0, 4500.0, 5400.0]
PITCH_TONE_HZ = [rpm / 60.0 * 2 for rpm in BAND_MECH_RPM]     # 120/150/180 Hz
ERPM_FIELD = [rpm * POLE_PAIRS / 100.0 for rpm in BAND_MECH_RPM]  # 216/270/324

CHIRP_START_S = 15.0
CHIRP_LEN_S = 6.0
CHIRP_F0, CHIRP_F1 = 20.0, 250.0
CHIRP_RESONANCE_HZ = 150.0
CHIRP_RESONANCE_GAIN = 3.0


def simulate(osc_scale: float = 1.0, noise_scale: float = 1.0,
             zeta: float = 0.35, include_chirp: bool = False) -> dict[str, np.ndarray]:
    """Signal generator. Scales let tests synthesise an "improved" flight:
    osc_scale < 1 -> weaker PID oscillation, noise_scale < 1 -> quieter motor
    noise in BOTH gyro and D-term (as if RPM filtering landed), higher zeta ->
    less step overshoot (~31% at 0.35, ~8% at 0.6)."""
    n = int(FS * DURATION_S)
    t = np.arange(n) / FS
    dt = 1.0 / FS

    # throttle profile: low / mid / high bands, 7 s each
    thr = np.where(t < 7.0, 1150.0, np.where(t < 14.0, 1400.0, 1750.0))
    band = np.select([t < 7.0, t < 14.0], [0, 1], default=2)
    if include_chirp:
        # keep throttle in the mid band during the chirp tail
        thr = np.where(t >= CHIRP_START_S, 1400.0, thr)
        band = np.where(t >= CHIRP_START_S, 1, band)

    # roll setpoint: smoothed square wave, +/-300 deg/s
    sp = np.sign(np.sin(2 * np.pi * t / 2.0)) * 300.0
    kernel = np.hanning(int(0.03 * FS)); kernel /= kernel.sum()
    sp_roll = np.convolve(sp, kernel, mode="same")

    # second-order response (zeta=0.35 -> ~31% overshoot), Euler integration
    wn = 30.0
    x, v = 0.0, 0.0
    resp = np.empty(n)
    for i in range(n):
        a = wn * wn * (sp_roll[i] - x) - 2 * zeta * wn * v
        v += a * dt
        x += v * dt
        resp[i] = x

    rng = np.random.default_rng(42)

    def tone(freq_by_band: list[float], amp: float, phase: float) -> np.ndarray:
        freqs = np.array(freq_by_band)[band]
        phase_arr = phase + 2 * np.pi * np.cumsum(freqs) / FS
        return amp * np.sin(phase_arr)

    motor_tone = tone([160.0, 200.0, 260.0], 12.0 * noise_scale, 0.7)  # drifts with throttle
    pid_osc = 40.0 * osc_scale * np.sin(2 * np.pi * 80.0 * t + 0.3)  # constant 80 Hz
    broadband = rng.normal(0.0, 2.0, n)

    gyro_roll = resp + pid_osc + motor_tone * 0.6 + broadband
    gyro_unfilt_roll = gyro_roll + rng.normal(0.0, 8.0, n) + 10.0 * np.sin(2 * np.pi * 340 * t)

    # D-term: derivative of gyro, dominated by HF motor noise
    d_roll = np.gradient(gyro_roll, dt) * 0.006 + tone([160.0, 200.0, 260.0], 90.0 * noise_scale, 1.1) \
        + rng.normal(0.0, 6.0 * noise_scale, n)
    p_roll = (sp_roll - gyro_roll) * 45.0 * 0.001
    i_roll = np.cumsum(sp_roll - gyro_roll) * 1e-6
    f_roll = np.gradient(sp_roll, dt) * 0.001

    pitch_gyro = 30.0 * np.sin(2 * np.pi * 1.1 * t) + rng.normal(0, 1.5, n) \
        + tone(PITCH_TONE_HZ, 4.0 * noise_scale, 0.2)
    yaw_gyro = rng.normal(0, 1.0, n)
    pitch_unfilt = pitch_gyro + rng.normal(0.0, 6.0, n) + 8.0 * np.sin(2 * np.pi * 320 * t)
    yaw_unfilt = yaw_gyro + rng.normal(0.0, 6.0, n)

    # --- chirp segment: replace roll stick with a frequency sweep ------------
    if include_chirp:
        chirp_mask = t >= CHIRP_START_S
        tau = t - CHIRP_START_S
        f_inst = CHIRP_F0 + (CHIRP_F1 - CHIRP_F0) * tau / CHIRP_LEN_S
        phase = 2 * np.pi * np.cumsum(f_inst) / FS
        sweep = 150.0 * np.sin(phase)
        gain = 0.8 + (CHIRP_RESONANCE_GAIN - 0.8) * np.exp(
            -((f_inst - CHIRP_RESONANCE_HZ) / 20.0) ** 2)
        sp_roll = np.where(chirp_mask, sweep, sp_roll)
        # overwrite the gyro on the chirp segment with gain(f) * setpoint
        gyro_roll = np.where(chirp_mask, gain * sweep + rng.normal(0, 1.0, n), gyro_roll)

    # eRPM field per motor = mechRPM * polePairs / 100, small per-motor spread
    erpm_base = np.array(ERPM_FIELD)[band]
    motors = [erpm_base * (1.0 + 0.01 * k) + rng.normal(0, 1.5, n) for k in range(4)]

    return {
        "time": (t * 1_000_000).astype(int),
        "sp_roll": sp_roll, "gyro_roll": gyro_roll, "gyro_unfilt_roll": gyro_unfilt_roll,
        "d_roll": d_roll, "p_roll": p_roll, "i_roll": i_roll, "f_roll": f_roll,
        "pitch_gyro": pitch_gyro, "yaw_gyro": yaw_gyro,
        "pitch_unfilt": pitch_unfilt, "yaw_unfilt": yaw_unfilt,
        "throttle": thr, "motors": motors,
    }


def to_csv(sim: dict[str, np.ndarray]) -> str:
    n = len(sim["time"])
    cols = {
        "time": sim["time"],
        "setpoint[0]": sim["sp_roll"], "setpoint[1]": np.zeros(n), "setpoint[2]": np.zeros(n),
        "setpoint[3]": sim["throttle"],
        "rcCommand[0]": sim["sp_roll"] / 3.0, "rcCommand[1]": np.zeros(n),
        "rcCommand[2]": np.zeros(n), "rcCommand[3]": sim["throttle"],
        "axisP[0]": sim["p_roll"], "axisP[1]": np.zeros(n), "axisP[2]": np.zeros(n),
        "axisI[0]": sim["i_roll"], "axisI[1]": np.zeros(n), "axisI[2]": np.zeros(n),
        "axisD[0]": sim["d_roll"], "axisD[1]": np.zeros(n), "axisD[2]": np.zeros(n),
        "axisF[0]": sim["f_roll"], "axisF[1]": np.zeros(n), "axisF[2]": np.zeros(n),
        "gyroADC[0]": sim["gyro_roll"], "gyroADC[1]": sim["pitch_gyro"],
        "gyroADC[2]": sim["yaw_gyro"],
        "gyroUnfilt[0]": sim["gyro_unfilt_roll"],
        "gyroUnfilt[1]": sim["pitch_unfilt"], "gyroUnfilt[2]": sim["yaw_unfilt"],
        "motor[0]": sim["throttle"], "motor[1]": sim["throttle"],
        "motor[2]": sim["throttle"], "motor[3]": sim["throttle"],
        "eRPM[0]": sim["motors"][0], "eRPM[1]": sim["motors"][1],
        "eRPM[2]": sim["motors"][2], "eRPM[3]": sim["motors"][3],
    }
    header = ",".join(cols.keys())
    rows = [",".join(f"{cols[name][i]:.3f}" if name != "time" else str(cols[name][i])
                     for name in cols) for i in range(n)]
    return "\n".join([header, *rows]) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="output CSV path")
    parser.add_argument("--osc-scale", type=float, default=1.0, help="PID oscillation amplitude scale")
    parser.add_argument("--noise-scale", type=float, default=1.0, help="D-term motor noise scale")
    parser.add_argument("--zeta", type=float, default=0.35, help="step response damping (0.35 ~ 31%% overshoot)")
    parser.add_argument("--chirp", action="store_true", help="replace the tail with a 20-250Hz sweep + 150Hz resonance")
    args = parser.parse_args()

    out = args.output
    sim = simulate(osc_scale=args.osc_scale, noise_scale=args.noise_scale, zeta=args.zeta,
                   include_chirp=args.chirp)
    out.write_text(to_csv(sim), encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size/1024:.0f} KB)")
