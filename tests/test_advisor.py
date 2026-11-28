"""Tuning advisor: merging intents, conservative conflicts, safety passthrough."""

from fpv_tune.core.diagnoser import diagnose
from fpv_tune.core.models import AnalysisReport, CraftSpec
from fpv_tune.core.paramdb import ParamDB
from fpv_tune.core.safety import SafetyEngine
from fpv_tune.core.tuning_advisor import recommend

CRAFT = CraftSpec(frame_size_in=5, style="freestyle", firmware_version="4.5.1",
                  bidirectional_dshot=True)
DB = ParamDB()
ENGINE = SafetyEngine(DB)


def test_recommend_from_symptoms_only_is_preview():
    diagnosis = diagnose("翻滚之后会弹回来")
    plan = recommend(CRAFT, None, diagnosis=diagnosis, db=DB, engine=ENGINE)
    assert plan.changes
    params = {c.param for c in plan.changes}
    assert params == {"roll_d_gain", "d_min_roll"}
    assert set(plan.missing_baseline) == params
    assert not plan.cli_commands and not plan.rollback_commands
    assert plan.verification_steps


def test_stop_warning_takes_precedence_over_tunable_symptom():
    diagnosis = diagnose("电机很烫而且翻滚之后会弹回来")
    plan = recommend(CRAFT, None, diagnosis=diagnosis, db=DB, engine=ENGINE)
    assert plan.stop_and_warn
    assert not plan.changes and not plan.cli_commands and not plan.rollback_commands


def test_recommend_from_report_only(synth_log_path):
    from fpv_tune.core.blackbox_analyzer import analyze
    from fpv_tune.core.decode import decode_file
    report = analyze(decode_file(synth_log_path))
    plan = recommend(CRAFT, None, report=report, db=DB, engine=ENGINE)
    params = {c.param for c in plan.changes}
    assert params == {"dterm_lpf1_dyn_max_hz"}
    change = plan.changes[0]
    assert int(change.to_value) < int(change.from_value)


def test_recommend_without_inputs_returns_questions():
    plan = recommend(CRAFT, None, db=DB, engine=ENGINE)
    assert not plan.changes
    assert plan.followup_questions


def test_recommend_respects_current_config(diff_45):
    diagnosis = diagnose("大油门会抖")
    plan = recommend(CRAFT, {"tpa_rate": "60"}, diagnosis=diagnosis, db=DB, engine=ENGINE)
    tpa = next(c for c in plan.changes if c.param == "tpa_rate")
    assert tpa.from_value == "60" and float(tpa.to_value) > 60


def test_blocked_plan_is_flagged():
    current = {"tpa_rate": "65", "dyn_notch_count": "0", "rpm_filter_harmonics": "0"}
    plan = recommend(CRAFT, current, diagnosis=diagnose("大油门会抖"), db=DB, engine=ENGINE)
    assert plan.safety.verdict == "blocked"
    assert plan.changes and not plan.cli_commands and not plan.rollback_commands
