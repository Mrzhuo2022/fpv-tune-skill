"""Hardware-aware tuning migration."""

from fpv_tune.core.migration import migrate_tuning
from fpv_tune.core.models import CraftSpec
from fpv_tune.core.paramdb import ParamDB
from fpv_tune.core.safety import SafetyEngine
from fpv_tune.core.diff_parser import parse_diff

REF_5IN = CraftSpec(frame_size_in=5, prop_size_in=5, motor_kv=1750, battery_cells=6,
                    auw_g=650, style="freestyle", firmware_version="4.5.1")


def test_migration_scales_pd_by_prop_size(diff_45):
    target = CraftSpec(frame_size_in=7, prop_size_in=7, motor_kv=1300, battery_cells=6,
                       auw_g=1100, style="freestyle", firmware_version="4.5.1",
                       bidirectional_dshot=True)
    result = migrate_tuning(diff_45, REF_5IN, target, None, ParamDB(), SafetyEngine())
    assert result.ok
    changes = {c.param: c for c in result.changes}
    # ref roll_p_gain=45 * 0.91 inertia factor -> lower than 45
    if "roll_p_gain" in changes:
        assert float(changes["roll_p_gain"].to_value) < 45.0
    if "roll_d_gain" in changes:
        assert float(changes["roll_d_gain"].to_value) > 40.0
    assert any("桨径" in r for r in result.scaling_reasons)


def test_migration_filters_shift_with_kv(diff_45):
    target = CraftSpec(frame_size_in=5, prop_size_in=5, motor_kv=2750, battery_cells=4,
                       style="freestyle", firmware_version="4.5.1", bidirectional_dshot=True)
    result = migrate_tuning(diff_45, REF_5IN, target, None, ParamDB(), SafetyEngine())
    hz_changes = [c for c in result.changes if c.param.endswith("hz")]
    assert any("转速潜力" in r for r in result.scaling_reasons)
    # higher KV*S (11000 vs 10500) -> filter cutoffs move up or stay
    assert all(float(c.to_value) >= 0.95 * float(c.from_value) for c in hz_changes)


def test_hardware_params_never_migrate(diff_45):
    target = CraftSpec(frame_size_in=5, prop_size_in=5, motor_kv=1750, battery_cells=6,
                       style="freestyle", firmware_version="4.5.1", bidirectional_dshot=True)
    result = migrate_tuning(diff_45, REF_5IN, target, None, ParamDB(), SafetyEngine())
    migrated = {c.param for c in result.changes}
    assert "motor_poles" not in migrated
    assert "vbat_sag_compensation" not in migrated
    assert any("motor_poles" in s for s in result.stripped)


def test_no_bdshot_strips_rpm_filter(diff_45):
    target = CraftSpec(frame_size_in=5, prop_size_in=5, motor_kv=1750, battery_cells=6,
                       style="freestyle", firmware_version="4.5.1",
                       bidirectional_dshot=False)
    result = migrate_tuning(diff_45, REF_5IN, target, None, ParamDB(), SafetyEngine())
    migrated = {c.param for c in result.changes}
    assert "rpm_filter_q" not in migrated
    assert "rpm_filter_min_hz" not in migrated


def test_migration_to_modern_release_renders_base_and_peak_d(diff_45):
    target = CraftSpec(frame_size_in=7, prop_size_in=7, motor_kv=1300, battery_cells=6,
                       style="longrange", firmware_version="2025.12.5",
                       bidirectional_dshot=True)
    current = ParamDB().defaults("2025.12")
    result = migrate_tuning(diff_45, REF_5IN, target, current)
    assert not result.input_warnings
    assert "set d_max_roll" in result.cli_commands
    assert "set d_min_roll" not in result.cli_commands
    assert "set d_roll" in result.cli_commands
    restored = parse_diff(result.rollback_commands, "2025.12.5").settings
    assert restored["roll_d_gain"] == current["roll_d_gain"]
    assert restored["d_min_roll"] == current["d_min_roll"]


def test_migration_without_target_config_is_preview(diff_45):
    target = CraftSpec(frame_size_in=7, prop_size_in=7, style="freestyle",
                       firmware_version="4.5.1", bidirectional_dshot=True)
    result = migrate_tuning(diff_45, REF_5IN, target, None, ParamDB(), SafetyEngine())
    assert result.first_flight_checklist
    assert result.missing_baseline
    assert not result.cli_commands and not result.rollback_commands
