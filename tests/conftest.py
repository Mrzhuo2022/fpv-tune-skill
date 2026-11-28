from __future__ import annotations

from pathlib import Path

import pytest

from scripts.generate_synth_log import simulate, to_csv

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "assets" / "samples"


@pytest.fixture(scope="session")
def diff_45() -> str:
    return (SAMPLES / "diff_5inch_freestyle_45.txt").read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def diff_44() -> str:
    return (SAMPLES / "diff_5inch_legacy_44.txt").read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def synth_log_path(tmp_path_factory) -> str:
    path = tmp_path_factory.mktemp("blackbox") / "synthetic.csv"
    path.write_text(to_csv(simulate()), encoding="utf-8")
    return str(path)
