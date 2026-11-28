"""Before/after log comparison (tuning-loop closure)."""

from __future__ import annotations

import pytest

from fpv_tune.core.compare import compare_reports
from fpv_tune.core.blackbox_analyzer import analyze
from fpv_tune.core.decode import decode_csv_text

from scripts.generate_synth_log import simulate, to_csv


@pytest.fixture(scope="module")
def reports(tmp_path_factory):
    """Original flight + an 'improved' flight (weaker oscillation, cleaner D, less overshoot)."""
    paths = []
    # "after" mimics a real successful step: lower P killed the 80 Hz
    # oscillation, heavier D-term filtering crushed the HF motor noise while
    # the low-frequency control content stayed put, and damping rose.
    for name, kwargs in {
        "before": dict(),
        "after": dict(osc_scale=0.25, noise_scale=0.05, zeta=0.6),
    }.items():
        path = tmp_path_factory.mktemp("cmp") / f"{name}.csv"
        path.write_text(to_csv(simulate(**kwargs)), encoding="utf-8")
        paths.append(analyze(decode_csv_text(path.read_text(encoding="utf-8"))))
    return paths


def test_improved_flight_detected(reports):
    before, after = reports
    assert before.ok and after.ok
    result = compare_reports(before, after)
    assert result["ok"]
    assert result["verdict"] == "improved"
    osc = result["deltas"]["oscillation_db"]
    roll_deltas = {k: v for k, v in osc.items() if k.startswith("roll")}
    assert roll_deltas and all(d <= -3.0 for d in roll_deltas.values()), roll_deltas
    # the tuning step also quieted the motor harmonics on pitch: any delta there
    # must be an improvement (fade/disappear), never a regression
    pitch_deltas = [d for k, d in osc.items() if k.startswith("pitch")]
    assert all(d <= 3.0 for d in pitch_deltas), pitch_deltas
    assert result["deltas"]["d_noise_ratio"]["roll"] <= -0.10
    assert result["deltas"]["overshoot_pct"]["roll"] <= -8.0
    assert "再来一轮" in result["next_step"] or "停手" in result["next_step"]


def test_identical_logs_unchanged(reports):
    before, _ = reports
    result = compare_reports(before, before)
    assert result["verdict"] == "unchanged"
    assert result["findings"]


def test_regressed_flight_flags_rollback(reports):
    before, after = reports          # "after" is better than "before" -> reversed = regression
    result = compare_reports(after, before)
    assert result["verdict"] == "regressed"
    assert "回退" in result["next_step"]


def test_unanalysable_input_reports_why():
    from fpv_tune.core.models import AnalysisReport
    bad = AnalysisReport(ok=False, message="too short")
    good = AnalysisReport(ok=True)
    result = compare_reports(bad, good)
    assert not result["ok"]
    assert "before" in result["message"]


def test_analysis_report_has_summary(synth_log_path):
    from fpv_tune.core.decode import decode_file
    report = analyze(decode_file(synth_log_path))
    assert report.summary
    assert "首要" in report.summary or "异常" in report.summary


def test_missing_axis_is_not_reported_as_disappearing_oscillation():
    from fpv_tune.core.models import AnalysisReport, OscillationPeak
    before = AnalysisReport(log_info={"gyro_axes": ["roll"], "spectrum_bands": ["low"]},
                            oscillations=[OscillationPeak("roll", "low", 80, 20, "gyro")])
    after = AnalysisReport(log_info={"gyro_axes": ["pitch"], "spectrum_bands": ["low"]})
    result = compare_reports(before, after)
    assert result["verdict"] == "inconclusive"
    assert not result["deltas"]["oscillation_db"]


def test_different_sample_rates_are_inconclusive():
    from fpv_tune.core.models import AnalysisReport
    before = AnalysisReport(log_info={"sample_rate_hz": 1000})
    after = AnalysisReport(log_info={"sample_rate_hz": 2000})
    assert compare_reports(before, after)["verdict"] == "inconclusive"
