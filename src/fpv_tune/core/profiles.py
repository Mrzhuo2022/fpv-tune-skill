"""Select an informational starting profile for the craft."""

from __future__ import annotations

import json
from importlib import resources
from functools import lru_cache

from .diff_parser import supported_firmware
from .models import CraftSpec
from .paramdb import ParamDB


@lru_cache(maxsize=1)
def _profiles() -> dict:
    text = resources.files("fpv_tune.data").joinpath("machine-profiles.json").read_text("utf-8")
    return json.loads(text)


def match_profile(craft: CraftSpec) -> dict:
    """Pick the best-fitting profile dict for a craft spec."""
    data = _profiles()
    if not craft.supports_quad_tuning:
        return data["specialty"]
    size = craft.prop_size_in or craft.frame_size_in
    candidates = []
    for profile in data["profiles"]:
        match = profile["match"]
        styles = match["styles"]
        if styles and craft.style not in styles:
            continue
        lo, hi = match.get("frame_min_in"), match.get("frame_max_in")
        if lo is None:
            # An explicitly named machine family (whoop/cinewhoop).
            return profile
        if size is None or not lo <= size < hi:
            continue
        candidates.append((not styles, hi - lo, profile))
    return min(candidates, key=lambda candidate: candidate[:2])[2] if candidates else data["fallback"]


def typical_auw_g(frame_size_in: float | None) -> float | None:
    if frame_size_in is None:
        return None
    table = _profiles()["typical_auw_g"]
    key = str(int(round(frame_size_in)))
    return table.get(key)


def get_profile(craft: CraftSpec, db: ParamDB | None = None) -> dict:
    """Return a complete starting-tune proposal for the craft.

    Output keys: profile info, start config (only tuned-domain params that
    differ from firmware defaults), per-param reasons, notes, assumptions.
    """
    db = db or ParamDB()
    profile = match_profile(craft)
    assumptions: list[str] = []
    numeric_reference = profile.get("numeric_reference", True)
    if craft.firmware_version and not supported_firmware(craft.firmware_version):
        numeric_reference = False
        assumptions.append("当前固件版本暂无已校对的数值映射，可先使用档案中的检查建议")
    start: dict[str, str] = {}
    if numeric_reference:
        defaults = db.defaults(craft.firmware_version or "4.5")
        start = {name: value for name, value in defaults.items() if db.category(name) == "pid"}
        start.update({name: str(value) for name, value in profile.get("overrides", {}).items()})

    if craft.bidirectional_dshot is None:
        assumptions.append("双向 DShot 状态未知。使用 RPM 滤波前核对电调支持与电机磁极数")
    if craft.bidirectional_dshot is False:
        assumptions.append("该机未开双向 DShot：RPM 滤波不可用，噪声防护弱一档，调参请更保守")

    return {
        "profile_id": profile["id"],
        "profile_name": profile["name_zh"],
        "craft": craft.to_dict(),
        "start_config": start,
        "reasons": profile.get("reasons", {}) if numeric_reference else {},
        "notes": profile.get("notes", []),
        "assumptions": assumptions,
        "summary": (f"机型档案【{profile['name_zh']}】"
                    + (f"，数值参考基于 Betaflight {craft.firmware_version or '4.5'}"
                       if numeric_reference else "，先按机型检查建议建立基线")),
    }
