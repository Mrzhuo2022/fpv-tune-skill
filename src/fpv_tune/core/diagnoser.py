"""Natural-language symptom diagnosis against the bundled symptom knowledge base."""

from __future__ import annotations

import json
import re
from importlib import resources
from functools import lru_cache

from .models import Cause, DiagnosisReport, SymptomMatch

MAX_QUESTIONS = 5

# negation handling: a hit like "电机不烫" / "motors not hot" must not count as
# the symptom. Chinese negators are single chars placed right before the
# keyword inside the match; English ones are words. Negators that the pattern
# itself starts with ("不跟手") are legitimate symptom text and are exempt.
_NEGATION_CHARS = set("不没无非别")
_NEGATION_EN_RE = re.compile(r"\b(?:not|no|never)\b|n't", re.IGNORECASE)
_SYMPTOM_NEGATIONS = ("不了", "不稳", "不平", "没反应", "没有反应", "没画面", "没有画面")


def _is_negated(text: str, match: re.Match) -> bool:
    phrase = match.group(0)
    if _NEGATION_EN_RE.search(phrase):
        # "motors not hot" - the negator sits inside the phrase but is usually
        # not its first word; "not tracking" style symptom text is rare enough
        # that we accept this heuristic.
        first_word = re.match(r"[A-Za-z']+", phrase)
        if not first_word or _NEGATION_EN_RE.search(first_word.group(0)) is None:
            return True
    positions = [i for i, ch in enumerate(phrase) if ch in _NEGATION_CHARS]
    if (positions and positions[0] > 0
            and not phrase[positions[0]:].startswith(_SYMPTOM_NEGATIONS)):
        return True                            # 否定词在短语中部：电机**不**烫
    prefix = text[max(0, match.start() - 2):match.start()]
    if any(ch in _NEGATION_CHARS for ch in prefix):
        # 否定词紧贴命中前方：没有过冲 / didn't overshoot
        if not (prefix in phrase or phrase.startswith(tuple(_NEGATION_CHARS))):
            return True
    return False


@lru_cache(maxsize=1)
def _rules() -> dict:
    text = resources.files("fpv_tune.data").joinpath("symptom-rules.json").read_text("utf-8")
    return json.loads(text)


def diagnose(description: str) -> DiagnosisReport:
    """Match a colloquial (zh/en) fault description against known symptoms."""
    report = DiagnosisReport()
    text = (description or "").strip()
    if not text:
        report.ok = False
        report.message = "请描述飞行中遇到的具体现象（例如：电机很烫、翻滚后弹回来、大油门会抖）"
        return report

    matched: list[SymptomMatch] = []
    questions: list[str] = []
    warns: list[str] = []
    actions: list[str] = []
    triage_steps: list[str] = []

    for symptom in _rules()["symptoms"]:
        evidence: list[str] = []
        for pattern in symptom["patterns"]:
            for hit in re.finditer(pattern, text, re.IGNORECASE):
                if _is_negated(text, hit):
                    continue                    # "电机不烫" is not motors_hot
                evidence.append(hit.group(0))
        if evidence:
            matched.append(SymptomMatch(
                symptom["id"], symptom["name_zh"], evidence[:3], symptom.get("risk", "low")))
            questions.extend(symptom.get("questions", []))
            if symptom.get("risk") == "high" and symptom.get("stop_warn"):
                warns.append(symptom["stop_warn"])
            triage_steps.extend(symptom.get("triage_steps", []))
            actions.extend(adj["reason"] for adj in symptom.get("adjustments", []) if adj.get("reason"))

    if not matched:
        report.ok = False
        report.message = (
            "没有匹配到已知的调参症状。常见可描述的症状有：电机发烫、翻滚后回弹、"
            "打杆过冲、高频抖动/电机嘶叫、低频晃动、桨洗抖动、软绵绵不跟手、"
            "角度漂移、转弯甩尾、大油门才抖、打杆延迟。"
            "如果现象不在其中，也可以提供黑盒日志（analyze_blackbox）做客观分析")
        return report

    # merge causes: confidence boosts when several symptoms point at one cause
    cause_conf: dict[str, float] = {}
    cause_meta: dict[str, dict] = {}
    for symptom in _rules()["symptoms"]:
        if not any(m.matched_symptom == symptom["id"] for m in matched):
            continue
        for cause in symptom["causes"]:
            cid = cause["id"]
            cause_conf[cid] = min(1.0, cause_conf.get(cid, 0.0) + cause["confidence"])
            cause_meta[cid] = cause

    causes = [
        Cause(c["name_zh"], round(min(0.95, conf), 2), c["explanation_zh"])
        for cid, conf in sorted(cause_conf.items(), key=lambda kv: -kv[1])
        for c in [cause_meta[cid]]
    ][:6]

    # highest risk first in questions, keep order otherwise
    report.matches = sorted(matched, key=lambda m: {"high": 0, "medium": 1, "low": 2}[m.risk])
    report.causes = causes
    report.followup_questions = list(dict.fromkeys(questions))[:MAX_QUESTIONS]
    report.stop_and_warn = list(dict.fromkeys(warns))
    report.triage_steps = list(dict.fromkeys(triage_steps))
    report.recommended_actions = report.stop_and_warn or report.triage_steps or list(dict.fromkeys(actions))
    return report


def adjustment_rules_for(symptom_ids: list[str]) -> list[dict]:
    """Raw adjustment intents for matched symptoms (consumed by tuning_advisor)."""
    intents: list[dict] = []
    for symptom in _rules()["symptoms"]:
        if symptom["id"] in symptom_ids:
            intents.extend(symptom.get("adjustments", []))
    return intents
