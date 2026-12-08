"""Pin skill wording to the plan-phase reconciliation route."""

from __future__ import annotations

from guard_paths import REPO
from ruamel.yaml import YAML

PLUGIN = REPO / "plugins" / "gw" / "skills"


def _text(name: str) -> str:
    path = PLUGIN / name / "SKILL.md"
    assert path.is_file(), f"{path} is missing"
    return " ".join(path.read_text(encoding="utf-8").split())


def test_reconciling_spec_documents_the_plan_phase_entry() -> None:
    text = _text("reconciling-spec")
    assert "phase: plan" in text
    assert "keeps `phase: plan`" in text
    assert "spec_baseline" in text
    assert "Landed since your design" in text


def test_workflow_documents_the_same_phase_completion() -> None:
    assert "same-phase completion" in _text("workflow")


def test_reconciling_spec_frontmatter_is_valid_yaml() -> None:
    path = PLUGIN / "reconciling-spec" / "SKILL.md"
    assert path.is_file(), f"{path} is missing"
    frontmatter = path.read_text(encoding="utf-8").split("---", 2)[1]
    parsed = YAML(typ="safe").load(frontmatter)
    assert parsed["name"] == "reconciling-spec"
    assert "phase: plan" in parsed["description"]
