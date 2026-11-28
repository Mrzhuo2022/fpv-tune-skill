"""Blackbox analysis golden case against the synthetic log.

Ground truth in the generated synthetic log:
- roll: constant 80 Hz PID oscillation        -> detected at 80±5 Hz, all bands
- pitch: 120->180 Hz drifting motor tone      -> classified as motor noise
- roll step response: ~31% dynamic overshoot + oscillation ripple (~38% apparent)
- roll axisD: >150 Hz energy ratio ~0.5       -> filtering-too-light finding
"""

from __future__ import annotations

import numpy as np
import pytest

from fpv_tune.core.blackbox_analyzer import analyze
from fpv_tune.core.decode import decode_csv_text, decode_file


def test_decode_csv_explorer_dialect(synth_log_path):
    log = decode_file(synth_log_path)
    assert log.fs is not None and abs(log.fs - 2000) < 5
    assert set(log.gyro) == {"roll", "pitch", "yaw"}
    assert log.setpoint["roll"] is not None
    assert log.has_dterm and log.has_throttle
    assert log.duration_s > 20


def test_decode_csv_legacy_3x_column_names():
    # 3.x-era spellings: rcCommands / setpointRate
    csv_text = (
        "time,rcCommands[0],rcCommands[1],rcCommands[2],setpointRate[0],"
        "gyroADC[0],gyroADC[1],gyroADC[2],gyroPIDderiv[0]\n"
        + "\n".join(
            f"{i},{10*(i%3)-10},{0},{0},{10*(i%3)-10},{5*(i%3)-5},{0},{0},{i%7-3}"
            for i in range(4000))
        + "\n"
    )
    log = decode_csv_text(csv_text)
    assert "roll" in log.setpoint
    assert "roll" in log.axis_d                    # gyroPIDderiv -> axisD


def test_golden_case_constant_oscillation(synth_log_path):
    report = analyze(decode_file(synth_log_path))
    assert report.ok
    roll_gyro = [p for p in report.oscillations
                 if p.axis == "roll" and p.source == "gyro"]
    assert roll_gyro, "expected roll gyro peaks"
    # strongest peak in every band is the 80 Hz PID oscillation
    for band in ("low", "mid", "high"):
        peaks = [p.freq_hz for p in roll_gyro if p.throttle_band == band]
        assert peaks and abs(peaks[0] - 80.0) <= 5.0, (band, peaks)


def test_golden_case_motor_noise_classification(synth_log_path):
    report = analyze(decode_file(synth_log_path))
    # with eRPM in the log the drift heuristic is superseded by exact locking:
    # the drifting pitch tone (120 -> 180 Hz) must be identified as motor noise
    assert report.motor_harmonics, "pitch motor tone must be eRPM-locked"
    pitch = {p.throttle_band: p.freq_hz for p in report.oscillations
             if p.axis == "pitch" and p.source == "gyro"}
    assert pitch.get("low", 0) < pitch.get("high", 0)
    assert any("锁定" in f and "pitch" in f for f in report.findings), report.findings


def test_golden_case_step_overshoot(synth_log_path):
    report = analyze(decode_file(synth_log_path))
    steps = [s for s in report.step_response if s.axis == "roll"]
    assert steps and steps[0].detected >= 10
    overshoot = steps[0].overshoot_pct
    assert overshoot is not None and 25 <= overshoot <= 50, overshoot
    assert any("过冲" in f for f in report.findings)


def test_golden_case_dterm_noise(synth_log_path):
    report = analyze(decode_file(synth_log_path))
    ratio = report.noise.d_noise_ratio.get("roll", 0)
    assert ratio >= 0.45, ratio
    assert any("滤波不足" in f or "噪声占比过高" in f for f in report.findings)


def test_too_short_log_rejected():
    t = np.arange(400) / 2000.0
    csv_text = "time,gyroADC[0],gyroADC[1],gyroADC[2]\n" + "\n".join(
        f"{int(t[i]*1e6)},{0.0},{0.0},{0.0}" for i in range(len(t)))
    report = analyze(decode_csv_text(csv_text))
    assert not report.ok
    assert "太短" in report.message


def test_missing_optional_samples_do_not_shift_channels():
    log = decode_csv_text("\ufefftime (ms),gyroADC[0],axisD[0],setpoint[0]\n"
                          "0,0,0,0\n1,5,NA,20\n2,10,2,30\n")
    assert log.gyro["roll"].tolist() == [0, 5, 10]
    assert log.setpoint["roll"].tolist() == [0, 20, 30]
    assert log.time_s.tolist() == [0, .001, .002]
    assert not log.axis_d and log.meta["warnings"]


def test_mixed_frame_csv_keeps_flight_frames_only():
    log = decode_csv_text("time (us),gyroADC[0]\nI,0,1\nP,500,2\nS,700,10\nI,1000,3\n")
    assert log.gyro["roll"].tolist() == [1, 2, 3]


@pytest.mark.parametrize("value", ["1000", "999", "NaN", ""])
def test_invalid_timestamps_are_rejected(value):
    with pytest.raises(ValueError):
        decode_csv_text(f"time,gyroADC[0]\n1000,1\n{value},2\n")


def test_raw_rc_deflection_is_not_angular_setpoint():
    log = decode_csv_text("time,gyroADC[0],rcCommand[0]\n0,0,0\n1000,5,250\n")
    assert not log.setpoint
