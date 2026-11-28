"""Profile matching, shared API layer, and renderer."""

import pytest

from fpv_tune import api
from fpv_tune.core.models import CraftSpec
from fpv_tune.core.profiles import get_profile, match_profile
from fpv_tune.core.renderer import render_set_commands


def test_profile_match_7in_longrange():
    profile = match_profile(CraftSpec(frame_size_in=7, style="longrange"))
    assert profile["id"] == "7in-longrange"
    data = get_profile(CraftSpec(frame_size_in=7, style="longrange", firmware_version="4.5.1"))
    assert float(data["start_config"]["roll_p_gain"]) < 45
    assert float(data["start_config"]["roll_d_gain"]) > 40
    assert data["start_config"]["dyn_notch_min_hz"] == "60"


def test_profile_match_5in_race_beats_freestyle_window():
    profile = match_profile(CraftSpec(frame_size_in=5, style="race"))
    assert profile["id"] == "5in-race"


def test_profile_fallback_when_no_size():
    profile = get_profile(CraftSpec(style="freestyle"))
    assert profile["profile_id"] == "generic-quad"
    assert not profile["start_config"]


@pytest.mark.parametrize(("craft", "expected"), [
    ({"style": "室内机"}, "whoop"),
    ({"style": "涵道机", "prop_size_in": 3.5}, "cinewhoop"),
    ({"style": "race", "prop_size_in": 2.3}, "toothpick"),
    ({"style": "freestyle", "prop_size_in": 4.45}, "3in-freestyle"),
    ({"style": "longrange", "prop_size_in": 6.05}, "midrange-quad"),
    ({"style": "longrange", "prop_size_in": 10}, "heavy-lift"),
    ({"style": "race", "prop_size_in": 5, "airframe": "hex"}, "specialty-airframe"),
])
def test_representative_profile_routes(craft, expected):
    assert api.get_profile_api(craft)["profile_id"] == expected


def test_renderer_uses_firmware_spelling():
    commands = render_set_commands({"d_min_roll": "34", "roll_d_gain": "45"}, "2026.6.2")
    assert "set d_roll = 34" in commands
    assert "set d_max_roll = 45" in commands
    assert commands.rstrip().endswith("save")


# ---------------------------------------------------------------------------
# api layer
# ---------------------------------------------------------------------------

def test_api_parse_diff(diff_44):
    data = api.parse_diff_api(diff_44)
    assert data["firmware"]["version"] == "4.4.2"
    assert data["legacy_names_mapped"]
    assert data["differences_vs_default"]


def test_api_explain_param_legacy_name():
    data = api.explain_param_api("p_roll")
    assert data["ok"]
    assert data["param"] == "roll_p_gain"
    assert data["legacy_name"] == "p_roll"
    assert data["desc_zh"]


def test_api_explain_param_unknown():
    data = api.explain_param_api("definitely_not_a_param")
    assert not data["ok"]


def test_api_check_config_blocked(diff_45):
    data = api.check_config_api(diff_text=diff_45, craft={"frame_size_in": 5})
    assert data["verdict"] in ("safe", "caution", "blocked")
    assert isinstance(data["findings"], list)


def test_api_diagnose_and_profile_roundtrip():
    diag = api.diagnose_api("电机很烫")
    assert diag["ok"]
    profile = api.get_profile_api({"frame_size_in": 5, "style": "freestyle"})
    assert profile["profile_id"] == "5in-freestyle"


MODERN_DUMP = (
    "# Betaflight / STM32F405 (EXAMPLE) 2026.6.2\n"
    "set d_roll = 30\nset d_max_roll = 40\nset dshot_bidir = ON\n"
)


def test_recommend_renders_complete_reversible_modern_pair():
    plan = api.recommend_api(diff_text=MODERN_DUMP, symptom_description="翻滚之后会弹回来")
    assert not plan["input_warnings"]
    assert "set d_max_roll = 46" in plan["cli_commands"]
    assert "set d_roll = 34" in plan["cli_commands"]
    assert "set d_max_roll = 40" in plan["rollback_commands"]
    assert "set d_roll = 30" in plan["rollback_commands"]


def test_recommend_does_not_use_assumed_value_as_rollback():
    plan = api.recommend_api(diff_text=MODERN_DUMP.replace("set d_roll = 30\n", ""),
                             symptom_description="翻滚之后会弹回来")
    assert plan["missing_baseline"] == ["d_min_roll"]
    assert not plan["cli_commands"] and not plan["rollback_commands"]


def test_conflicting_firmware_and_dshot_hide_commands():
    for craft in ({"firmware_version": "4.5.1"}, {"bidirectional_dshot": False}):
        plan = api.recommend_api(craft=craft, diff_text=MODERN_DUMP,
                                 symptom_description="翻滚之后会弹回来")
        assert plan["input_warnings"]
        assert not plan["cli_commands"] and not plan["rollback_commands"]
        assert api.check_config_api(diff_text=MODERN_DUMP, craft=craft)["verdict"] == "blocked"


def test_bad_log_is_reported_instead_of_silently_recommending(tmp_path):
    plan = api.recommend_api(diff_text=MODERN_DUMP, symptom_description="翻滚之后会弹回来",
                             log_path=str(tmp_path / "missing.csv"))
    assert plan["input_warnings"] and not plan["cli_commands"]


def test_outside_supported_firmware_remains_read_only():
    unknown = MODERN_DUMP.replace("2026.6.2", "2026.12.0")
    plan = api.recommend_api(diff_text=unknown, symptom_description="翻滚之后会弹回来")
    assert plan["changes"] and plan["input_warnings"]
    assert not plan["cli_commands"]
    assert api.check_config_api(diff_text=unknown)["verdict"] == "blocked"


def test_explain_param_uses_version_for_changed_d_semantics():
    assert api.explain_param_api("d_roll", "4.5.5")["param"] == "roll_d_gain"
    assert api.explain_param_api("d_roll", "2025.12.5")["param"] == "d_min_roll"
    assert api.explain_param_api("d_roll")["name_resolution_note"]


@pytest.mark.parametrize("airframe_config", [
    "mixer FLYING_WING", "mixer TRI", "mixer HEX6X", "mixer OCTOX8",
    "mixer CUSTOM", "set mixer_type = FIXED_WING", "feature 3D",
])
def test_special_mixer_protects_all_parameter_workflows(airframe_config):
    dump = f"{MODERN_DUMP}\n{airframe_config}\n"
    plan = api.recommend_api(diff_text=dump, symptom_description="翻滚之后会弹回来")
    assert plan["input_warnings"] and not plan["cli_commands"] and not plan["changes"]
    verdict = api.check_config_api(diff_text=dump)
    assert any(finding["rule"] == "unsupported_airframe" for finding in verdict["findings"])
    migrated = api.migrate_api(dump, {"frame_size_in": 5}, {"frame_size_in": 7}, MODERN_DUMP)
    assert not migrated["ok"] and not migrated["cli_commands"]


def test_migrate_rejects_special_airframe_declared_by_user():
    result = api.migrate_api(MODERN_DUMP, {"airframe": "quad"}, {"airframe": "wing"}, MODERN_DUMP)
    assert not result["ok"]
    assert not result["cli_commands"] and not result["rollback_commands"]


def test_common_quad_mixer_is_supported():
    plan = api.recommend_api(diff_text=MODERN_DUMP + "mixer QUADX\nfeature -3D\n",
                             symptom_description="翻滚之后会弹回来")
    assert plan["cli_commands"]


def test_triage_takes_precedence_over_other_tunable_symptoms():
    plan = api.recommend_api(diff_text=MODERN_DUMP, symptom_description="Angle下不稳，翻滚之后会弹回来")
    assert plan["triage_steps"] and not plan["cli_commands"] and not plan["changes"]
