"""A dispatch rule's `loadout` field: the fold, config-load checks and provenance."""

from __future__ import annotations

from pathlib import Path

import pytest
from gw_kernel.workspace.dispatch import resolve_dispatch
from gw_kernel.workspace.dispatch_config import load_dispatch_config, run_dispatch_rules
from gw_kernel.workspace.dispatch_projection import build_dispatch_projection
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import layout_for

ATTRIBUTES = {"stage": "execute", "has_plan": True}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _loadout(root: Path, name: str, **fields: str) -> None:
    body = "".join(f"{key}: {value}\n" for key, value in fields.items())
    _write(root / "loadouts" / f"{name}.md", f"---\n{body}---\n")


def _layout(root: Path, *rules: str):
    _write(root / "workspace.yaml", "version: 1\nworkflow_config: dispatch.yaml\n")
    _write(root / "dispatch.yaml", "pipeline:\n  rules:\n" + "".join(f"    - {rule}\n" for rule in rules))
    return layout_for(root)


def _fold(root: Path, *rules: str):
    return resolve_dispatch(ATTRIBUTES, rules=load_dispatch_config(_layout(root, *rules)).rules)


def test_loadout_supplies_only_what_it_sets(tmp_path: Path) -> None:
    _loadout(tmp_path, "fast", agent="claude", effort="low", model="haiku")
    _loadout(tmp_path, "plain", agent="claude")
    result = _fold(tmp_path, "{match: {}, model: opus}", "{match: {}, loadout: plain}")
    assert result.profile.model == "opus"
    assert result.profile.loadout is not None and result.profile.loadout.name == "plain"
    result = _fold(tmp_path, "{match: {}, model: opus}", "{match: {}, loadout: fast}")
    assert (result.profile.model, result.profile.reasoning_effort) == ("haiku", "low")


def test_agent_differing_loadout_resets_model_and_effort_first(tmp_path: Path) -> None:
    _loadout(tmp_path, "cx", agent="codex")
    result = _fold(tmp_path, "{match: {}, model: opus, reasoning_effort: high}", "{match: {}, loadout: cx}")
    assert (result.profile.agent, result.profile.model, result.profile.reasoning_effort) == ("codex", None, None)
    assert result.provenance["model"].reason == "agent-change"


def test_same_rule_fields_override_loadout_and_later_rules_keep_it(tmp_path: Path) -> None:
    _loadout(tmp_path, "fast", agent="claude", effort="low", model="haiku")
    result = _fold(tmp_path, "{match: {}, loadout: fast, model: sonnet}", "{match: {}, reasoning_effort: high}")
    assert (result.profile.model, result.profile.reasoning_effort) == ("sonnet", "high")
    assert result.profile.loadout is not None
    assert result.provenance["model"].reason == "set"
    assert result.provenance["reasoning_effort"].rule.index == 1


def test_only_the_last_loadout_counts(tmp_path: Path) -> None:
    _loadout(tmp_path, "a", agent="claude", model="haiku")
    _loadout(tmp_path, "b", agent="claude", effort="low", model="sonnet")
    cleared = _fold(tmp_path, "{match: {}, model: opus}", "{match: {}, loadout: a}", "{match: {}, loadout: null}")
    assert cleared.profile.model == "opus" and cleared.profile.loadout is None
    assert "loadout" not in cleared.provenance
    replaced = _fold(tmp_path, "{match: {}, loadout: b}", "{match: {}, loadout: a}")
    assert (replaced.profile.model, replaced.profile.reasoning_effort) == ("haiku", None)


def test_agent_change_away_from_the_loadout_clears_it(tmp_path: Path) -> None:
    _loadout(tmp_path, "fast", agent="claude", effort="low", model="haiku")
    result = _fold(tmp_path, "{match: {}, loadout: fast}", "{match: {}, agent: codex}")
    assert result.profile.loadout is None
    assert (result.profile.agent, result.profile.model, result.profile.reasoning_effort) == ("codex", None, None)
    assert "loadout" not in result.provenance


def test_loadout_with_a_different_agent_on_the_rule_is_a_config_error(tmp_path: Path) -> None:
    _loadout(tmp_path, "fast", agent="claude")
    with pytest.raises(WorkspaceError, match=r"dispatch\.yaml: rule 0: .*fast.*claude"):
        _fold(tmp_path, "{match: {}, loadout: fast, agent: codex}")
    assert _fold(tmp_path, "{match: {}, loadout: fast, agent: claude}").profile.agent == "claude"


def test_effort_without_a_model_is_refused_even_from_a_loadout(tmp_path: Path) -> None:
    _loadout(tmp_path, "eff", agent="claude", effort="low")
    with pytest.raises(WorkspaceError, match="Set a model"):
        _fold(tmp_path, "{match: {}, loadout: eff}")
    assert _fold(tmp_path, "{match: {}, loadout: eff, model: opus}").profile.reasoning_effort == "low"


def test_missing_or_broken_loadout_stops_config_load_even_when_the_rule_does_not_match(tmp_path: Path) -> None:
    layout = _layout(tmp_path, "{match: {stage: finish}, loadout: ghost}")
    with pytest.raises(WorkspaceError, match=r"dispatch\.yaml: rule 0: loadout 'ghost'"):
        load_dispatch_config(layout)
    _write(tmp_path / "loadouts" / "ghost.md", "---\nagent: nonsense\n---\n")
    with pytest.raises(WorkspaceError, match=r"rule 0: loadout 'ghost'.*agent"):
        load_dispatch_config(layout)


def test_loadouts_folder_is_read_only_when_a_rule_names_a_loadout(tmp_path: Path) -> None:
    _write(tmp_path / "loadouts" / "broken.md", "---\nagent: nonsense\n---\n")
    config = load_dispatch_config(_layout(tmp_path, "{match: {}, model: opus}"))
    assert config.loadout_names == ()


def test_provenance_names_the_rule_and_the_loadout(tmp_path: Path) -> None:
    _loadout(tmp_path, "fast", agent="claude", model="haiku")
    result = _fold(tmp_path, "{name: pick, match: {}, loadout: fast}", "{match: {}, reasoning_effort: null}")
    model = result.provenance["model"]
    assert (model.reason, model.loadout, model.rule.name, model.rule.index) == ("loadout", "fast", "pick", 0)
    assert result.provenance["loadout"].loadout == "fast"
    assert result.provenance["reasoning_effort"].loadout is None


def test_listing_and_projection_carry_the_field(tmp_path: Path) -> None:
    _loadout(tmp_path, "fast", agent="claude", model="haiku")
    layout = _layout(tmp_path, "{match: {}, loadout: fast}")
    assert run_dispatch_rules(layout).rules[0].fields["loadout"] == "fast"
    assert load_dispatch_config(layout).loadout_names == ("fast",)
    rules = build_dispatch_projection(layout)["dispatch"]["rules"]  # type: ignore[index]
    assert rules[0]["fields"]["loadout"] == "fast"


def test_no_loadout_leaves_the_profile_and_provenance_as_before(tmp_path: Path) -> None:
    result = _fold(tmp_path, "{match: {}, model: opus}")
    assert result.profile.loadout is None
    assert set(result.provenance) == {"skill", "mode", "prompt_tail", "agent", "model", "reasoning_effort"}
