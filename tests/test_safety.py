"""Three-layer safety engine behaviour."""

import pytest

from fpv_tune.core.models import CraftSpec
from fpv_tune.core.paramdb import ParamDB
from fpv_tune.core.safety import SafetyEngine


def make_craft(**kw) -> CraftSpec:
    defaults = dict(frame_size_in=5, style="freestyle", firmware_version="4.5.1",
                    bidirectional_dshot=True)
    defaults.update(kw)
    return CraftSpec(**defaults)


def test_amplitude_clamp_d_gain():
    engine = SafetyEngine()
    final, verdict = engine.check_changes({"roll_d_gain": "80"}, {"roll_d_gain": "40"})
    assert final["roll_d_gain"] == "52"            # 40 * 1.3
    assert any(f.rule == "amplitude_clamped" for f in verdict.findings)
    assert verdict.verdict == "caution"


def test_hard_cap_blocks_extreme_p():
    engine = SafetyEngine()
    final, verdict = engine.check_changes({"roll_p_gain": "200"}, {"roll_p_gain": "45"})
    assert verdict.verdict == "blocked"
    assert final["roll_p_gain"] == "45"            # rejected -> baseline kept


def test_range_clamp_outside_firmware_limits():
    engine = SafetyEngine()
    final, verdict = engine.check_changes({"dyn_notch_q": "5000"}, {"dyn_notch_q": "300"})
    assert final["dyn_notch_q"] == "1000"          # db max
    assert any(f.rule == "range_clamped" for f in verdict.findings)


def test_filter_floor_upheld():
    engine = SafetyEngine()
    # baseline 100 allows -40% -> 60, which is below the 75 Hz floor: floor wins
    final, verdict = engine.check_changes(
        {"dterm_lpf1_dyn_max_hz": "60"}, {"dterm_lpf1_dyn_max_hz": "100"})
    assert final["dterm_lpf1_dyn_max_hz"] == "75"  # floor from param-db
    assert any(f.rule == "filter_floor" for f in verdict.findings)


def test_no_notch_with_d_is_blocked():
    engine = SafetyEngine()
    _, verdict = engine.check_changes(
        {"dyn_notch_count": "0", "rpm_filter_harmonics": "0"},
        {"dyn_notch_count": "3", "rpm_filter_harmonics": "3", "roll_d_gain": "40"})
    assert verdict.verdict == "blocked"
    assert any(f.rule == "no_notch_with_d" for f in verdict.findings)


def test_missing_bdshot_premise_warns():
    engine = SafetyEngine()
    _, verdict = engine.check_changes(
        {"tpa_rate": "70"}, {"tpa_rate": "65"}, make_craft(bidirectional_dshot=None))
    assert any(f.rule == "bdshot_unknown" for f in verdict.findings)
    assert verdict.verdict == "caution"


def test_validate_config_static_detection():
    engine = SafetyEngine()
    verdict = engine.validate_config(
        {"roll_p_gain": "160", "roll_d_gain": "40"}, make_craft())
    assert verdict.verdict == "blocked"
    assert any(f.rule == "p_cap_exceeded" for f in verdict.findings)


def test_clamp_record_matches_final_value():
    engine = SafetyEngine()
    final, verdict = engine.check_changes({"feedforward_boost": "5"}, {"feedforward_boost": "15"})
    for clamp in verdict.clamps:
        if clamp.param == "feedforward_boost":
            assert clamp.clamped_to == final["feedforward_boost"]


def test_safe_change_passes_clean():
    engine = SafetyEngine(ParamDB())
    final, verdict = engine.check_changes(
        {"tpa_rate": "70"}, {"tpa_rate": "65"}, make_craft())
    assert final["tpa_rate"] == "70"
    assert verdict.verdict == "safe"


@pytest.mark.parametrize("value", ["nan", "inf", "1e2", "40.5"])
def test_invalid_integer_setting_is_blocked(value):
    settings = {"roll_p_gain": value}
    engine = SafetyEngine()
    assert engine.validate_config(settings, make_craft()).verdict == "blocked"
    _, verdict = engine.check_changes(settings, {"roll_p_gain": "45"}, make_craft())
    assert verdict.verdict == "blocked"


def test_rpm_harmonics_do_not_count_as_filtering_when_bdshot_is_off():
    craft = make_craft(bidirectional_dshot=False)
    final = SafetyEngine().validate_config({"dyn_notch_count": "0", "rpm_filter_harmonics": "3"},
                                           craft)
    assert any(f.rule == "no_notch_with_d" for f in final.findings)


def test_rounding_does_not_cross_amplitude_bound():
    final, _ = SafetyEngine().check_changes({"roll_p_gain": "70"}, {"roll_p_gain": "46"}, make_craft())
    assert int(final["roll_p_gain"]) <= 46 * 1.25
