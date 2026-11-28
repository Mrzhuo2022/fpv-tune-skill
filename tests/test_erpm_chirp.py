"""eRPM harmonic analysis and frequency-sweep analysis."""

from __future__ import annotations

import numpy as np
import pytest

from fpv_tune.core.blackbox_analyzer import analyze
from fpv_tune.core.chirp import analyse_chirp, detect_chirp
from fpv_tune.core.decode import decode_csv_text, decode_file
from fpv_tune.core.erpm import fundamental_hz, suggest_min_hz

from scripts.generate_synth_log import (
    CHIRP_RESONANCE_HZ, ERPM_FIELD, MOTOR_POLES, simulate, to_csv,
)


@pytest.fixture(scope="module")
def report(synth_log_path):
    return analyze(decode_file(synth_log_path), MOTOR_POLES)


# ---------------------------------------------------------------------------
# decode + eRPM
# ---------------------------------------------------------------------------

def test_erpm_columns_decoded_all_motors(synth_log_path):
    log = decode_file(synth_log_path)
    assert sorted(log.erpm) == ["0", "1", "2", "3"]
    # field = mechRPM * polePairs / 100 in each throttle band
    med = float(np.median(log.erpm["0"]))
    assert any(abs(med - expected) < 10 for expected in ERPM_FIELD)


def test_fundamental_hz_conversion():
    # 216 field units -> 3600 mechRPM -> 60 Hz fundamental
    assert abs(float(fundamental_hz(216.0, MOTOR_POLES)) - 60.0) < 0.01


# ---------------------------------------------------------------------------
# harmonic locking
# ---------------------------------------------------------------------------

def test_pitch_tone_locks_as_order_2(report):
    pitch = [h for h in report.motor_harmonics if h["axis"] == "pitch"]
    assert len(pitch) == 3                       # one per throttle band
    for h in pitch:
        assert abs(h["harmonic_order"] - 2.0) <= 0.1


def test_constant_pid_oscillation_not_locked(report):
    """The synthetic 80 Hz roll oscillation is constant while eRPM changes:
    it must NOT be classified as motor noise."""
    roll = [h for h in report.motor_harmonics if h["axis"] == "roll"]
    assert all(h["peak_hz"] > 100 for h in roll), "80 Hz PID oscillation leaked into harmonics"
    assert any("80" in f and "稳定振荡" in f for f in report.findings)


def test_drifting_tone_locked_as_noninteger(report):
    """roll tone 160->200->260 Hz tracks eRPM but not at a whole order."""
    roll = [h for h in report.motor_harmonics if h["axis"] == "roll"]
    assert len(roll) == 3
    assert any("非整数阶" in f for f in report.findings)


def test_min_hz_suggestion_covers_idle(synth_log_path):
    log = decode_file(synth_log_path)
    advice = suggest_min_hz(log, motor_poles=MOTOR_POLES)
    assert advice is not None
    # idle fundamental ~61 Hz -> suggested floor must sit at/below it
    assert advice["suggested_rpm_filter_min_hz"] <= advice["idle_fundamental_hz"] + 1


def test_min_hz_intent_flow(report):
    from fpv_tune.core.models import AnalysisReport, CraftSpec
    from fpv_tune.core.paramdb import ParamDB
    from fpv_tune.core.safety import SafetyEngine
    from fpv_tune.core.tuning_advisor import recommend
    plan = recommend(
        CraftSpec(frame_size_in=5, firmware_version="4.5.1", bidirectional_dshot=True),
        {"rpm_filter_harmonics": "3", "rpm_filter_min_hz": "100"},
        report=AnalysisReport(motor_harmonics=report.motor_harmonics,
                              rpm_min_hz_advice=report.rpm_min_hz_advice),
        db=ParamDB(), engine=SafetyEngine())
    params = {c.param: c for c in plan.changes}
    assert "rpm_filter_harmonics" not in params
    assert "rpm_filter_min_hz" in params, "idle-uncovered floor must be recommended"
    # advice says 50 Hz, but the safety engine limits one step to -40% of 100 -> 60
    assert params["rpm_filter_min_hz"].to_value == "60"
    assert any(c.param == "rpm_filter_min_hz" and "100" in c.reason for c in plan.changes)


def test_unknown_poles_dont_produce_order_or_min_hz(synth_log_path):
    report = analyze(decode_file(synth_log_path))
    assert report.motor_harmonics
    assert all(h["harmonic_order"] is None for h in report.motor_harmonics)
    assert report.rpm_min_hz_advice is None


# ---------------------------------------------------------------------------
# chirp
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def chirp_report(tmp_path_factory):
    path = tmp_path_factory.mktemp("chirp") / "chirp.csv"
    path.write_text(to_csv(simulate(include_chirp=True)), encoding="utf-8")
    return analyze(decode_csv_text(path.read_text(encoding="utf-8")))


def test_chirp_segment_detected(chirp_report):
    assert chirp_report.chirp_analysis is not None
    assert chirp_report.chirp_analysis["detected"]
    seg = chirp_report.chirp_analysis["segment"]
    assert seg["axis"] == "roll"
    assert seg["end_s"] - seg["start_s"] >= 2.0


def test_chirp_resonance_found_near_planted_freq(chirp_report):
    peaks = chirp_report.chirp_analysis["resonances"]
    assert peaks, "planted 150 Hz resonance must be found"
    best = peaks[0]
    assert abs(best["freq_hz"] - CHIRP_RESONANCE_HZ) <= 20
    assert best["gain"] >= 1.5


def test_no_chirp_in_normal_log(report):
    assert report.chirp_analysis is None


def test_chirp_excluded_from_step_analysis(chirp_report):
    """The sweep is not stick-bang: steps on roll must come from the square-wave
    head of the log only, and the chirp findings are present."""
    steps = [s for s in chirp_report.step_response if s.axis == "roll"]
    assert steps and steps[0].detected >= 5
    assert any("扫频" in f for f in chirp_report.findings)


def test_detect_chirp_message_when_absent(synth_log_path):
    log = decode_file(synth_log_path)
    assert detect_chirp(log) is None
    result = analyse_chirp(log)
    assert not result["detected"]
    assert "chirp" in result["message"] or "扫频" in result["message"]
