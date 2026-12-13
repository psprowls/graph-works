"""`resolve_loadout`: final values, the source of each, findings and the content hash."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from loadout_files import loadout
from loadouts_io import Overrides, Source, resolve_loadout


def _simple(folder: Path, name: str = "reviewer.md", *extra: str) -> None:
    loadout(folder, name, "agent: claude", "model: opus", "effort: high", "initial_prompt: Review.", *extra)


def test_a_loadout_resolves_to_its_values_each_sourced_to_its_file_and_layer(tmp_path: Path) -> None:
    _simple(tmp_path)

    result = resolve_loadout(tmp_path, "reviewer")

    assert result.ok
    resolved = result.resolved
    assert resolved is not None
    assert (resolved.name, resolved.agent, resolved.layer) == ("reviewer", "claude", "shared")
    assert dict(resolved.values) == {
        "agent": "claude",
        "model": "opus",
        "effort": "high",
        "initial_prompt": "Review.",
    }
    assert resolved.sources["model"] == Source("file", file="reviewer.md", layer="shared")
    assert set(resolved.sources) == set(resolved.values)


def test_a_local_file_replaces_the_shared_one_and_sources_name_the_local_layer(tmp_path: Path) -> None:
    _simple(tmp_path)
    loadout(tmp_path, "reviewer.local.md", "agent: claude", "model: sonnet")

    resolved = resolve_loadout(tmp_path, "reviewer").resolved

    assert resolved is not None
    assert dict(resolved.values) == {"agent": "claude", "model": "sonnet"}
    assert resolved.layer == "local"
    assert resolved.sources["model"] == Source("file", file="reviewer.local.md", layer="local")


def test_overrides_replace_model_effort_and_prompt_and_nothing_else(tmp_path: Path) -> None:
    _simple(tmp_path, "reviewer.md", "output_style: terse")

    resolved = resolve_loadout(
        tmp_path, "reviewer", Overrides(model="haiku", effort="low", initial_prompt="Other.")
    ).resolved

    assert resolved is not None
    assert resolved.values["model"] == "haiku"
    assert resolved.values["effort"] == "low"
    assert resolved.values["initial_prompt"] == "Other."
    assert resolved.values["output_style"] == "terse"
    assert resolved.values["agent"] == "claude"
    assert resolved.sources["model"] == Source("override")
    assert resolved.sources["initial_prompt"] == Source("override")
    assert resolved.sources["output_style"] == Source("file", file="reviewer.md", layer="shared")


def test_an_override_fills_a_field_the_loadout_does_not_set(tmp_path: Path) -> None:
    loadout(tmp_path, "bare.md", "agent: codex")

    resolved = resolve_loadout(tmp_path, "bare", Overrides(model="m")).resolved

    assert resolved is not None
    assert resolved.values["model"] == "m"
    assert "effort" not in resolved.values


def test_the_agent_cannot_be_overridden() -> None:
    assert set(Overrides.__dataclass_fields__) == {"model", "effort", "initial_prompt"}
    with pytest.raises(TypeError):
        Overrides(agent="codex")  # type: ignore[call-arg]


def test_list_and_env_values_carry_a_source_per_entry(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "plugins: [x@m, y@m]", "env:", "  A: '1'", "  B: '2'")

    resolved = resolve_loadout(tmp_path, "a").resolved

    assert resolved is not None
    file_source = Source("file", file="a.md", layer="shared")
    assert resolved.entry_sources["plugins"] == {"x@m": file_source, "y@m": file_source}
    assert resolved.entry_sources["env"] == {"A": file_source, "B": file_source}
    assert "model" not in resolved.entry_sources


def test_a_source_can_say_it_was_inherited_from_a_parent() -> None:
    inherited = Source("parent", file="base.md", layer="shared", parent="base")

    assert (inherited.kind, inherited.parent) == ("parent", "base")
    assert (inherited.file, inherited.layer) == ("base.md", "shared")


def test_an_unknown_name_fails_with_a_finding_instead_of_raising(tmp_path: Path) -> None:
    _simple(tmp_path)

    result = resolve_loadout(tmp_path, "nope")

    assert not result.ok
    assert result.resolved is None
    assert [f.severity for f in result.findings] == ["error"]
    assert "nope" in result.findings[0].message


def test_a_missing_folder_is_an_unknown_name(tmp_path: Path) -> None:
    assert not resolve_loadout(tmp_path / "absent", "x").ok


def test_a_loadout_with_an_error_fails_and_names_its_findings(tmp_path: Path) -> None:
    loadout(tmp_path, "broken.md", "model: x", "bogus: 1")

    result = resolve_loadout(tmp_path, "broken")

    assert not result.ok
    assert result.resolved is None
    messages = " ".join(f.message for f in result.findings)
    assert "missing field `agent`" in messages
    assert "unknown field 'bogus'" in messages


def test_warnings_are_carried_on_a_resolved_loadout(tmp_path: Path) -> None:
    loadout(tmp_path, "noisy.md", "agent: claude", body="prose\n")

    result = resolve_loadout(tmp_path, "noisy")

    assert result.ok
    assert [f.severity for f in result.findings] == ["warning"]
    assert result.resolved is not None
    assert result.resolved.findings == result.findings


# --- content hash -----------------------------------------------------------------


def _hash(folder: Path, name: str = "a", overrides: Overrides | None = None) -> str:
    resolved = resolve_loadout(folder, name, overrides).resolved
    assert resolved is not None
    return resolved.content_hash


def test_the_hash_is_a_sha256_over_a_pinned_canonical_form(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "model: opus", "plugins: [x@m]", "env:", "  B: s", "  A: t")

    canonical = '{"env":["A","B"],"values":{"agent":"claude","model":"opus","plugins":["x@m"]}}'

    assert _hash(tmp_path) == hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def test_the_hash_ignores_env_values_but_not_env_names(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "env:", "  TOKEN: one")
    first = _hash(tmp_path)
    loadout(tmp_path, "a.md", "agent: claude", "env:", "  TOKEN: two")
    second = _hash(tmp_path)
    loadout(tmp_path, "a.md", "agent: claude", "env:", "  OTHER: one")
    third = _hash(tmp_path)

    assert first == second
    assert first != third


def test_any_other_difference_changes_the_hash(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "model: opus", "settings:", "  k: 1")
    base = _hash(tmp_path)
    loadout(tmp_path, "a.md", "agent: claude", "model: opus", "settings:", "  k: 2")
    changed_setting = _hash(tmp_path)
    loadout(tmp_path, "a.md", "agent: claude", "model: opus", "settings:", "  k: 1")

    assert changed_setting != base
    assert _hash(tmp_path, overrides=Overrides(model="haiku")) != base
    assert _hash(tmp_path, overrides=Overrides(initial_prompt="p")) != base


def test_an_override_equal_to_the_loadouts_own_value_keeps_the_hash(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "model: opus")

    assert _hash(tmp_path, overrides=Overrides(model="opus")) == _hash(tmp_path)


def test_the_hash_does_not_depend_on_where_the_folder_is_or_on_field_order(tmp_path: Path) -> None:
    one, two = tmp_path / "one" / "deep", tmp_path / "two"
    loadout(one, "a.md", "agent: claude", "model: opus", "effort: high")
    loadout(two, "a.md", "effort: high", "model: opus", "agent: claude")

    assert _hash(one) == _hash(two)


def test_the_canonical_form_is_ascii_json_so_the_hash_is_stable_across_platforms(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "initial_prompt: café")

    canonical = json.dumps(
        {"env": [], "values": {"agent": "claude", "initial_prompt": "café"}},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )

    assert "\\u00e9" in canonical
    assert _hash(tmp_path) == hashlib.sha256(canonical.encode("ascii")).hexdigest()
