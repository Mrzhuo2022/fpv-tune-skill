"""Check the official Agent Skills format and the resources the skill opens."""

from pathlib import Path
import re

from skills_ref import read_properties, validate

from fpv_tune import __version__

ROOT = Path(__file__).resolve().parents[1]


def test_official_agent_skills_spec():
    errors = validate(ROOT)
    assert not errors, errors
    properties = read_properties(ROOT)
    assert properties.metadata["version"] == __version__
    assert properties.license
    assert (ROOT / properties.license).is_file()


def test_skill_resources_are_relative_and_accessible():
    document = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    _, _, body = document.split("---", 2)
    targets = re.findall(r"\]\((references/[^)]+)\)", body)
    assert targets
    for target in targets:
        assert len(Path(target).parts) == 2
        assert (ROOT / target).is_file(), target
    assert len(body.splitlines()) < 500
