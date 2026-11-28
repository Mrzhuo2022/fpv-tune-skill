"""Loader for the bundled parameter database (param-db.json)."""

from __future__ import annotations

import json
from importlib import resources
from functools import lru_cache
from typing import Any

from .diff_parser import canonical_name as _canonical_name, firmware_family, supports_param


@lru_cache(maxsize=1)
def _load() -> dict[str, Any]:
    text = resources.files("fpv_tune.data").joinpath("param-db.json").read_text("utf-8")
    return json.loads(text)


class ParamDB:
    """Read-only accessor for parameter metadata, defaults and guardrails."""

    def __init__(self) -> None:
        self._db = _load()

    # -- parameter metadata --------------------------------------------------

    def lookup(self, name: str) -> dict[str, Any] | None:
        return self._db["params"].get(name)

    def find(self, name: str) -> tuple[str, dict[str, Any]] | None:
        """Resolve any firmware-era spelling (legacy <=4.4 or 4.6 d_max_*)
        -> (canonical name, meta)."""
        meta = self._db["params"].get(name)
        if meta is not None:
            return name, meta
        mapped = _canonical_name(name)
        if mapped != name:
            meta = self._db["params"].get(mapped)
            if meta is not None:
                return mapped, meta
        for param, meta in self._db["params"].items():
            if meta.get("legacy") == name:
                return param, meta
        return None

    def category(self, name: str) -> str:
        meta = self.lookup(name)
        return meta["category"] if meta else "other"

    def is_migratable(self, name: str) -> bool:
        return self.category(name) in self._db["guardrails"]["migratable_categories"]

    def is_numeric(self, name: str) -> bool:
        meta = self.lookup(name)
        return bool(meta and "min" in meta)

    def clamp_to_range(self, name: str, value: float) -> float:
        meta = self.lookup(name)
        if not meta or "min" not in meta:
            return value
        return max(float(meta["min"]), min(float(meta["max"]), value))

    def in_range(self, name: str, value: float) -> bool:
        meta = self.lookup(name)
        if not meta or "min" not in meta:
            return True
        return float(meta["min"]) <= value <= float(meta["max"])

    def valid_enum(self, name: str, value: str) -> bool:
        meta = self.lookup(name)
        if not meta or "enum" not in meta:
            return True
        return value in meta["enum"]

    # -- defaults -------------------------------------------------------------

    def defaults(self, fw_version: str = "4.5") -> dict[str, str]:
        merged: dict[str, str] = dict(self._db["defaults"]["4.5"])
        family = ".".join(map(str, firmware_family(fw_version)))
        merged.update(self._db["defaults"].get(family, {}))
        return {name: value for name, value in merged.items() if supports_param(name, fw_version)}

    def default_of(self, name: str, fw_version: str = "4.5") -> str | None:
        return self.defaults(fw_version).get(name)

    # -- guardrails ------------------------------------------------------------

    @property
    def amplitude_limits(self) -> dict[str, float]:
        return self._db["guardrails"]["amplitude"]

    @property
    def hard_caps(self) -> dict[str, float]:
        return self._db["guardrails"]["hard_caps"]

    @property
    def floor_hz(self) -> dict[str, float]:
        return self._db["guardrails"]["floor_hz"]

    @property
    def light_filter_threshold_hz(self) -> float:
        return self._db["guardrails"]["light_filter_threshold_hz"]
