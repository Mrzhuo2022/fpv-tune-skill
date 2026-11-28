"""Natural-language symptom matching (zh + en colloquial)."""

import pytest

from fpv_tune.core.diagnoser import diagnose


@pytest.mark.parametrize("text,expected", [
    ("电机烫得能煎蛋", "motors_hot"),
    ("翻滚之后会弹回来", "bounce_back"),
    ("一给大油门就嗡嗡抖", "throttle_osc"),
    ("飞起来软绵绵的不跟手", "mushy"),
    ("转弯的时候机头会甩出去", "yaw_slide"),
    ("motors get hot after one pack", "motors_hot"),
    ("it bounces back after flips", "bounce_back"),
    ("full throttle oscillation, low throttle fine", "throttle_osc"),
])
def test_matches_expected_symptom(text, expected):
    report = diagnose(text)
    assert report.ok
    ids = [m.matched_symptom for m in report.matches]
    assert expected in ids, (text, ids)


def test_high_risk_symptom_emits_stop_warning():
    report = diagnose("电机烫得能煎蛋")
    assert report.stop_and_warn, "hot motors must carry a stop-and-warn"
    assert report.recommended_actions == report.stop_and_warn


def test_causes_ranked_by_confidence():
    report = diagnose("电机很烫")
    confidences = [c.confidence for c in report.causes]
    assert confidences == sorted(confidences, reverse=True)


def test_multi_symptom_combines_questions():
    report = diagnose("电机烫，翻滚还会回弹")
    assert len(report.matches) >= 2
    assert report.followup_questions


def test_no_match_gives_guidance():
    report = diagnose("今天天气怎么样")
    assert not report.ok
    assert "黑盒" in report.message or "症状" in report.message


def test_empty_input():
    report = diagnose("")
    assert not report.ok


@pytest.mark.parametrize("text,forbidden", [
    ("电机不烫，但是翻滚会回弹", ["motors_hot"]),
    ("motors not hot, but flips bounce back", ["motors_hot"]),
    ("电机没有发热", ["motors_hot"]),
    ("没有过冲", ["overshoot"]),
    ("翻滚没弹回来", ["bounce_back"]),
])
def test_negated_phrases_do_not_match(text, forbidden):
    report = diagnose(text)
    ids = [m.matched_symptom for m in report.matches]
    for symptom in forbidden:
        assert symptom not in ids, (text, ids)


def test_negation_preserves_builtin_negative_patterns():
    # "不跟手" IS the mushy symptom (negation is part of the phrase itself)
    report = diagnose("飞起来不跟手")
    assert "mushy" in [m.matched_symptom for m in report.matches]


@pytest.mark.parametrize(("text", "symptom", "urgent"), [
    ("今天室内机解锁不了", "no_arm", False),
    ("遥控突然没反应", "link_loss", True),
    ("右后马达突然掉转", "esc_desync", True),
    ("飞控突然重启", "power_reset", True),
    ("图传没画面", "video_link", False),
    ("ANGLE不稳", "hold_mode", False),
    ("松杆之后不回水平", "angle_drift", False),
    ("低油门时有点抖", "low_throttle_osc", False),
    ("录像有果冻", "video_vibration", False),
    ("摇杆太灵", "rates_feel", False),
])
def test_specialist_symptom_routes(text, symptom, urgent):
    report = diagnose(text)
    assert symptom in {match.matched_symptom for match in report.matches}
    assert report.triage_steps
    assert bool(report.stop_and_warn) == urgent


def test_two_incidents_in_one_natural_description():
    report = diagnose("我的三寸 Cinewhoop 画面突然黑了，穿越机还在飞。另有一次升级 Betaflight 之后没法解锁。")
    assert {"no_arm", "video_link"} <= {match.matched_symptom for match in report.matches}
    assert any("status" in step for step in report.triage_steps)
    assert any("降落" in step for step in report.triage_steps)
