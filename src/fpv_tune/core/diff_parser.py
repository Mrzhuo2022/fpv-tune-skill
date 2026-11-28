"""Convert between Betaflight CLI names and stable internal parameter IDs."""

from __future__ import annotations

import re

from .models import AXES, CANONICAL_FW, FirmwareInfo, ParsedDiff

_FW_HEADER_RE = re.compile(
    r"#\s*(?P<variant>Betaflight|INAV|EmuFlight|Cleanflight|Rotorflight)\s*/\s*"
    r"(?P<target>.+?)\s+(?P<version>\d+\.\d+\.\d+)", re.IGNORECASE
)
_SET_RE = re.compile(r"^\s*set\s+(?P<name>[A-Za-z0-9_]+)\s*=\s*(?P<value>.*?)\s*$")
_PROFILE_RE = re.compile(r"^(profile|rateprofile)\s+(\d+)(?:\s+#.*)?$", re.IGNORECASE)
_PID_NAMES = {f"{axis}_{term}_gain": f"{term}_{axis}"
              for axis in AXES for term in ("p", "i", "d", "f")}
_ALIASES = {
    **{name: key for key, name in _PID_NAMES.items()},
    "gyro_lpf1_dyn_hz": "gyro_lpf1_dyn_max_hz",
    "gyro_lpf2_dyn_hz": "gyro_lpf2_dyn_max_hz",
    "dterm_lpf1_dyn_hz": "dterm_lpf1_dyn_max_hz",
    "dterm_lpf2_dyn_hz": "dterm_lpf2_dyn_max_hz",
    "d_max_gain": "d_min_gain",
    "d_min_boost_gain": "d_min_gain",
    "d_max_advance": "d_min_advance",
}
_MODERN_D_NAMES = {
    **{f"d_min_{axis}": f"d_{axis}" for axis in AXES},
    **{f"{axis}_d_gain": f"d_max_{axis}" for axis in AXES},
}
_MODERN_D_IDS = {name: key for key, name in _MODERN_D_NAMES.items()}
_SUPPORTED = {(4, 4), (4, 5), (2025, 12), (2026, 6)}
_UNAVAILABLE_44 = {"tpa_low_breakpoint", "tpa_low_always", "tpa_low_rate"}
_STANDARD_MIXERS = {"QUADX", "QUADP", "QUADX_1234"}


def firmware_family(version: str | None) -> tuple[int, ...]:
    if not version or not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version):
        return ()
    return tuple(int(p) for p in version.split(".")[:2])


def _modern_d(version: str | None) -> bool:
    family = firmware_family(version)
    return family == (4, 6) or family >= (2025, 12)


def canonical_name(name: str, fw_version: str | None = None) -> str:
    if name in _MODERN_D_IDS and (_modern_d(fw_version) or name.startswith("d_max_")):
        return _MODERN_D_IDS[name]
    return _ALIASES.get(name, name)


def firmware_name(name: str, fw_version: str) -> str:
    if _modern_d(fw_version) and name in _MODERN_D_NAMES:
        return _MODERN_D_NAMES[name]
    return _PID_NAMES.get(name, {"d_min_gain": "d_max_gain",
                                "d_min_advance": "d_max_advance"}.get(name, name))


def supported_firmware(version: str | None) -> bool:
    return firmware_family(version) in _SUPPORTED


def supports_param(name: str, version: str | None) -> bool:
    return firmware_family(version) != (4, 4) or name not in _UNAVAILABLE_44


def mixer_setting_airframe(settings: dict[str, str]) -> str | None:
    mixer_type = settings.get("mixer_type", "").upper()
    return mixer_type if mixer_type not in {"", "MULTIROTOR", "MULTI_ROTOR", "0"} else None


def parse_diff(text: str, firmware_hint: str | None = None) -> ParsedDiff:
    """Parse a diff/dump and flag inputs that cannot provide a single baseline."""
    result = ParsedDiff()
    fw = FirmwareInfo()
    entries: list[tuple[str, str]] = []
    profiles: dict[str, set[int]] = {"profile": set(), "rateprofile": set()}

    for line in text.splitlines():
        stripped = line.strip().lstrip("\ufeff")
        if not stripped:
            continue
        header = _FW_HEADER_RE.match(stripped)
        if header and not fw.version:
            fw.version = header.group("version")
            fw.raw_header = stripped
            fw.variant = header.group("variant").lower()
            fw.version_source = "header"
            continue
        match = _SET_RE.match(stripped)
        if match:
            entries.append((match.group("name").lower(), match.group("value").split("#")[0].strip()))
        elif not stripped.startswith(("#", "Entering CLI", "batch start", "batch end", "save")):
            result.other_commands.append(stripped)
            if selection := _PROFILE_RE.fullmatch(stripped):
                profiles[selection[1].lower()].add(int(selection[2]))
            command = stripped.split("#", 1)[0].upper().split()
            if command[:2] == ["FEATURE", "3D"]:
                result.airframe = "3D"
            elif command[:1] == ["MIXER"] and len(command) == 2 and result.airframe != "3D":
                result.airframe = "quad" if command[1] in _STANDARD_MIXERS else command[1]

    if not fw.version:
        raw = {name for name, _ in entries}
        if firmware_hint:
            fw.version = firmware_hint
            fw.version_source = "specified"
        else:
            fw.version = "2025.12" if any(f"d_max_{axis}" in raw for axis in AXES) else CANONICAL_FW
            fw.version_source = "assumed"
    result.multiple_profiles = any(len(indices) > 1 for indices in profiles.values())
    result.lines_parsed = len(entries)
    if not result.multiple_profiles:
        for raw_name, value in entries:
            name = canonical_name(raw_name, fw.version)
            result.settings[name] = value
            if name != raw_name:
                result.renamed_from[name] = raw_name
        result.airframe = mixer_setting_airframe(result.settings) or result.airframe
    result.firmware = fw
    return result
