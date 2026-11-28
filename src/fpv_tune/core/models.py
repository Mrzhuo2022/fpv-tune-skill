"""Core data models shared by every module.

Firmware naming convention
--------------------------
Internal IDs are stable across releases: ``roll_d_gain`` denotes peak D,
and ``d_min_roll`` denotes base D. Input and output translate CLI names.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from math import isfinite
from typing import Any

AXES = ("roll", "pitch", "yaw")
TERMS = ("p", "i", "d", "f")

# Default reference for informational estimates when no version is known.
CANONICAL_FW = "4.5"


# ---------------------------------------------------------------------------
# generic helpers
# ---------------------------------------------------------------------------

def to_plain(obj: Any) -> Any:
    """Recursively convert dataclasses to plain JSON-friendly structures."""
    if hasattr(obj, "__dataclass_fields__"):
        return {k: to_plain(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {k: to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    return obj


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if isfinite(value) else None
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if match:
        number = float(match.group(0))
        return number if isfinite(number) else None
    return None


def _as_int(value: Any) -> int | None:
    num = _as_float(value)
    return int(round(num)) if num is not None else None


# ---------------------------------------------------------------------------
# firmware / craft identification
# ---------------------------------------------------------------------------

@dataclass
class FirmwareInfo:
    """Firmware identification extracted from a diff/dump header."""

    variant: str = "betaflight"
    version: str = ""          # e.g. "4.5.1"
    target: str = ""           # e.g. "STM32F405 (S7X2)"
    raw_header: str = ""
    version_source: str = ""


@dataclass
class CraftSpec:
    """Hardware description of a quad. All fields optional/lenient."""

    frame_size_in: float | None = None
    style: str = "freestyle"
    motor_kv: int | None = None
    battery_cells: int | None = None
    prop_size_in: float | None = None
    auw_g: float | None = None
    bidirectional_dshot: bool | None = None
    firmware_version: str | None = None
    airframe: str | None = None

    STYLE_ALIASES = {
        "花飞": "freestyle", "自由飞": "freestyle", "freestyle": "freestyle",
        "竞速": "race", "比赛": "race", "race": "race", "racing": "race",
        "电影": "cinematic", "摄像": "cinematic", "cinematic": "cinematic", "cinema": "cinematic",
        "长航程": "longrange", "远航": "longrange", "longrange": "longrange", "lr": "longrange",
        "牙签": "toothpick", "toothpick": "toothpick",
        "室内机": "whoop", "空心杯": "whoop", "小圈机": "whoop", "tinywhoop": "whoop", "whoop": "whoop",
        "电影小圈机": "cinewhoop", "涵道机": "cinewhoop", "cinewhoop": "cinewhoop",
    }

    @property
    def supports_quad_tuning(self) -> bool:
        return self.airframe in (None, "quad")

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "CraftSpec":
        data = data or {}
        style_raw = str(data.get("style") or "freestyle").strip().lower()
        style = cls.STYLE_ALIASES.get(style_raw, style_raw)
        airframe = str(data.get("airframe") or "").strip().lower()
        if airframe in {"quadcopter", "四轴", "四旋翼", "标准四轴"}:
            airframe = "quad"
        bd = data.get("bidirectional_dshot")
        if isinstance(bd, str):
            value = bd.strip().lower()
            if value in ("1", "true", "yes", "on", "y", "是", "有", "开启"):
                bd = True
            elif value in ("0", "false", "no", "off", "n", "否", "无", "关闭"):
                bd = False
            else:
                bd = None
        return cls(
            frame_size_in=_as_float(data.get("frame_size_in") or data.get("frame_size")),
            style=style,
            motor_kv=_as_int(data.get("motor_kv") or data.get("kv")),
            battery_cells=_as_int(data.get("battery_cells") or data.get("cells")),
            prop_size_in=_as_float(data.get("prop_size_in") or data.get("prop_size")),
            auw_g=_as_float(data.get("auw_g") or data.get("weight_g")),
            bidirectional_dshot=bd,
            firmware_version=(str(data["firmware_version"]).strip()
                              if data.get("firmware_version") else None),
            airframe=airframe or None,
        )

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)

    def describe(self) -> str:
        bits = []
        if self.frame_size_in:
            bits.append(f'{self.frame_size_in:g}"')
        bits.append(self.style)
        if self.motor_kv:
            bits.append(f"{self.motor_kv}KV")
        if self.battery_cells:
            bits.append(f"{self.battery_cells}S")
        return " / ".join(bits)


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------

@dataclass
class ParsedDiff:
    """Result of parsing a Betaflight CLI ``diff`` / ``dump`` output."""

    firmware: FirmwareInfo = field(default_factory=FirmwareInfo)
    settings: dict[str, str] = field(default_factory=dict)   # canonical name -> value
    other_commands: list[str] = field(default_factory=list)  # resource/feature/map/...
    renamed_from: dict[str, str] = field(default_factory=dict)  # canonical -> original name
    lines_parsed: int = 0
    multiple_profiles: bool = False
    airframe: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class ParamDifference:
    param: str
    current: str
    default: str
    category: str


@dataclass
class DiffSummary:
    """Parsed config plus comparison against firmware defaults."""

    firmware: FirmwareInfo
    settings: dict[str, str]
    differences: list[ParamDifference]
    warnings: list[str]     # e.g. legacy names mapped, unknown params

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# ---------------------------------------------------------------------------
# blackbox analysis report
# ---------------------------------------------------------------------------

@dataclass
class OscillationPeak:
    axis: str                # roll | pitch | yaw | "all"
    throttle_band: str       # low | mid | high | full
    freq_hz: float
    magnitude: float         # relative, log-scaled PSD magnitude
    source: str              # gyro | dterm

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class StepResponse:
    axis: str
    detected: int            # number of steps analysed
    overshoot_pct: float | None
    bounce_count: float | None   # avg bounce-backs per step
    rise_time_ms: float | None

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class NoiseMetrics:
    d_noise_ratio: dict[str, float] = field(default_factory=dict)        # axis -> high-freq energy ratio of D term
    gyro_filter_atten_db: dict[str, float] = field(default_factory=dict) # axis -> unfilt-vs-filt attenuation

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class TrackingMetrics:
    rms_error: dict[str, float] = field(default_factory=dict)  # axis -> deg/s RMS(setpoint - gyro)

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class AnalysisReport:
    """Structured result of a blackbox log analysis."""

    ok: bool = True
    message: str = ""
    summary: str = ""                 # one-line headline for agents
    log_info: dict[str, Any] = field(default_factory=dict)
    oscillations: list[OscillationPeak] = field(default_factory=list)
    step_response: list[StepResponse] = field(default_factory=list)
    noise: NoiseMetrics = field(default_factory=NoiseMetrics)
    tracking: TrackingMetrics = field(default_factory=TrackingMetrics)
    motor_harmonics: list[dict[str, Any]] = field(default_factory=list)  # eRPM-locked noise peaks
    rpm_min_hz_advice: dict[str, Any] | None = None                     # idle-derived rpm_filter_min_hz
    chirp_analysis: dict[str, Any] | None = None                         # 4.6 sweep response, when detected
    findings: list[str] = field(default_factory=list)   # human-readable conclusions (zh)

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# ---------------------------------------------------------------------------
# safety engine
# ---------------------------------------------------------------------------

LEVELS = ("info", "warning", "caution", "blocked")
VERDICTS = ("safe", "caution", "blocked")


@dataclass
class SafetyFinding:
    level: str           # info | warning | caution | blocked
    rule: str            # rule identifier, e.g. "range_exceeded"
    message: str         # human-readable (zh)
    param: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class Clamp:
    """A requested change that was automatically limited by the amplitude guard."""

    param: str
    requested: str
    clamped_to: str

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class SafetyVerdict:
    verdict: str = "safe"                    # safe | caution | blocked
    findings: list[SafetyFinding] = field(default_factory=list)
    clamps: list[Clamp] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)   # unverified premises the user must confirm

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# ---------------------------------------------------------------------------
# tuning plans
# ---------------------------------------------------------------------------

CATEGORIES = ("pid", "filter", "feedforward", "rates", "tpa", "other")


@dataclass
class Change:
    param: str          # canonical name
    from_value: str
    to_value: str
    reason: str
    category: str = "other"

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class TunePlan:
    """A complete, safety-checked tuning proposal."""

    summary: str = ""
    changes: list[Change] = field(default_factory=list)
    safety: SafetyVerdict = field(default_factory=SafetyVerdict)
    cli_commands: str = ""          # paste-ready `set ...` block for target firmware
    rollback_commands: str = ""     # restore previous values
    verification_steps: list[str] = field(default_factory=list)
    followup_questions: list[str] = field(default_factory=list)  # agent may ask the user
    stop_and_warn: list[str] = field(default_factory=list)
    triage_steps: list[str] = field(default_factory=list)
    input_warnings: list[str] = field(default_factory=list)
    missing_baseline: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# ---------------------------------------------------------------------------
# diagnosis
# ---------------------------------------------------------------------------

@dataclass
class Cause:
    name: str
    confidence: float          # 0..1
    explanation: str           # zh
    risk: str = "low"          # low | medium | high

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class SymptomMatch:
    matched_symptom: str       # canonical symptom id
    display_name: str          # zh display name
    evidence: list[str]        # phrases that triggered the match
    risk: str = "low"

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


@dataclass
class DiagnosisReport:
    ok: bool = True
    message: str = ""
    matches: list[SymptomMatch] = field(default_factory=list)
    causes: list[Cause] = field(default_factory=list)
    followup_questions: list[str] = field(default_factory=list)
    stop_and_warn: list[str] = field(default_factory=list)   # urgent safety warnings (zh)
    recommended_actions: list[str] = field(default_factory=list)
    triage_steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)


# ---------------------------------------------------------------------------
# migration
# ---------------------------------------------------------------------------

@dataclass
class MigrationResult:
    ok: bool = True
    message: str = ""
    target_firmware: str = ""
    changes: list[Change] = field(default_factory=list)      # baseline -> migrated values
    scaling_reasons: list[str] = field(default_factory=list) # why each factor applied
    stripped: list[str] = field(default_factory=list)        # params intentionally NOT migrated
    safety: SafetyVerdict = field(default_factory=SafetyVerdict)
    cli_commands: str = ""
    rollback_commands: str = ""
    first_flight_checklist: list[str] = field(default_factory=list)
    input_warnings: list[str] = field(default_factory=list)
    missing_baseline: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return to_plain(self)
