"""`extends`, shadow extends and `replace`: inheritance, sources and the findings around them."""

from __future__ import annotations

from pathlib import Path

from loadout_files import loadout
from loadouts_io import Finding, PluginEntry, Source, load_loadouts, resolve_loadout, validate_loadouts

_BASE = Source("parent", file="base.md", layer="shared", parent="base")


def _messages(findings: tuple[Finding, ...], severity: str | None = None) -> str:
    return " | ".join(f.message for f in findings if severity is None or f.severity == severity)


def _own(folder: Path, name: str) -> tuple[Finding, ...]:
    item = load_loadouts(folder).get(name)
    assert item is not None
    return item.findings


# --- scalars, lists, env ------------------------------------------------------------


def test_a_child_inherits_what_it_does_not_set_and_replaces_scalars(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", "model: opus", "effort: high", "initial_prompt: Base.")
    loadout(tmp_path, "child.md", "agent: claude", "extends: base", "model: sonnet")

    resolved = resolve_loadout(tmp_path, "child").resolved

    assert resolved is not None
    assert dict(resolved.values) == {
        "agent": "claude",
        "model": "sonnet",
        "effort": "high",
        "initial_prompt": "Base.",
    }
    assert "extends" not in resolved.values
    assert resolved.sources["model"] == Source("file", file="child.md", layer="shared")
    assert resolved.sources["effort"] == _BASE
    assert resolved.sources["initial_prompt"] == _BASE


def test_a_child_list_is_added_to_the_parents_and_sources_tell_the_entries_apart(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", "disable_skills: [a, b]")
    loadout(tmp_path, "child.md", "agent: claude", "extends: base", "disable_skills: [c, a]")

    resolved = resolve_loadout(tmp_path, "child").resolved

    assert resolved is not None
    assert resolved.values["disable_skills"] == ["a", "b", "c"]
    own = Source("file", file="child.md", layer="shared")
    assert resolved.entry_sources["disable_skills"] == {"a": _BASE, "b": _BASE, "c": own}


def test_child_env_keys_are_merged_over_the_parents(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", "env:", "  A: base", "  B: base")
    loadout(tmp_path, "child.md", "agent: claude", "extends: base", "env:", "  B: child", "  C: child")

    resolved = resolve_loadout(tmp_path, "child").resolved

    assert resolved is not None
    assert resolved.values["env"] == {"A": "base", "B": "child", "C": "child"}
    own = Source("file", file="child.md", layer="shared")
    assert resolved.entry_sources["env"] == {"A": _BASE, "B": own, "C": own}


def test_a_chain_of_parents_resolves_and_names_the_parent_each_value_came_from(tmp_path: Path) -> None:
    loadout(tmp_path, "root.md", "agent: claude", "model: opus", "effort: low", "disable_skills: [r]")
    loadout(tmp_path, "mid.md", "agent: claude", "extends: root", "effort: high", "disable_skills: [m]")
    loadout(tmp_path, "leaf.md", "agent: claude", "extends: mid", "disable_skills: [l]")

    resolved = resolve_loadout(tmp_path, "leaf").resolved

    assert resolved is not None
    assert resolved.values["model"] == "opus"
    assert resolved.values["effort"] == "high"
    assert resolved.values["disable_skills"] == ["r", "m", "l"]
    assert resolved.sources["model"] == Source("parent", file="root.md", layer="shared", parent="root")
    assert resolved.sources["effort"] == Source("parent", file="mid.md", layer="shared", parent="mid")
    assert resolved.entry_sources["disable_skills"] == {
        "r": Source("parent", file="root.md", layer="shared", parent="root"),
        "m": Source("parent", file="mid.md", layer="shared", parent="mid"),
        "l": Source("file", file="leaf.md", layer="shared"),
    }


def test_the_content_hash_covers_inherited_values(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", "model: opus")
    loadout(tmp_path, "child.md", "agent: claude", "extends: base")
    loadout(tmp_path, "flat.md", "agent: claude", "model: opus")

    child = resolve_loadout(tmp_path, "child").resolved
    flat = resolve_loadout(tmp_path, "flat").resolved

    assert child is not None and flat is not None
    assert child.content_hash == flat.content_hash


# --- replace ------------------------------------------------------------------------


def test_replace_makes_the_childs_list_and_env_replace_the_parents(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", "disable_skills: [a, b]", "env:", "  A: base", "  B: base")
    loadout(
        tmp_path,
        "child.md",
        "agent: claude",
        "extends: base",
        "replace: [disable_skills, env]",
        "disable_skills: [c]",
        "env:",
        "  C: child",
    )

    resolved = resolve_loadout(tmp_path, "child").resolved

    assert resolved is not None
    assert resolved.values["disable_skills"] == ["c"]
    assert resolved.values["env"] == {"C": "child"}
    assert set(resolved.entry_sources["disable_skills"]) == {"c"}
    assert set(resolved.entry_sources["env"]) == {"C"}
    assert "replace" not in resolved.values


def test_replace_of_a_field_the_child_does_not_set_clears_it(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", "disable_skills: [a]", "disable_plugins: [p@m]")
    loadout(tmp_path, "child.md", "agent: claude", "extends: base", "replace: [disable_skills]")

    resolved = resolve_loadout(tmp_path, "child").resolved

    assert resolved is not None
    assert "disable_skills" not in resolved.values
    assert "disable_skills" not in resolved.entry_sources
    assert resolved.values["disable_plugins"] == ["p@m"]


def test_a_replace_entry_that_is_not_a_list_field_or_env_is_an_error(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude")
    loadout(tmp_path, "child.md", "agent: claude", "extends: base", "replace: [model, nope, env]")

    errors = _messages(_own(tmp_path, "child"), "error")

    assert "`replace` entry 'model'" in errors
    assert "`replace` entry 'nope'" in errors
    assert "'env'" not in errors
    assert not resolve_loadout(tmp_path, "child").ok


def test_replace_must_be_a_list_of_strings_and_extends_a_string(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "replace: env")
    loadout(tmp_path, "b.md", "agent: claude", "extends: [x]")

    assert "`replace` must be a list" in _messages(_own(tmp_path, "a"), "error")
    assert "`extends` must be a loadout name" in _messages(_own(tmp_path, "b"), "error")


# --- plugins ------------------------------------------------------------------------


def test_the_resolved_plugin_list_is_each_entry_resolved_against_the_file_that_declared_it(tmp_path: Path) -> None:
    loadout(tmp_path / "team", "base.md", "agent: claude", "plugins: [x@m, ./tools]")
    loadout(tmp_path / "team", "child.md", "agent: claude", "extends: base", "plugins: [y@m]")

    resolved = resolve_loadout(tmp_path / "team", "child").resolved

    assert resolved is not None
    assert resolved.values["plugins"] == ["x@m", "./tools", "y@m"]
    assert resolved.plugins == (
        PluginEntry("ref", "x@m"),
        PluginEntry("path", "./tools", tmp_path / "team" / "tools"),
        PluginEntry("ref", "y@m"),
    )


def test_replace_plugins_drops_the_inherited_plugin_entries(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", "plugins: [x@m]")
    loadout(tmp_path, "child.md", "agent: claude", "extends: base", "replace: [plugins]", "plugins: [y@m]")

    resolved = resolve_loadout(tmp_path, "child").resolved

    assert resolved is not None
    assert resolved.values["plugins"] == ["y@m"]
    assert resolved.plugins == (PluginEntry("ref", "y@m"),)


def test_a_loadout_without_extends_carries_its_own_plugins(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "plugins: [x@m]")

    resolved = resolve_loadout(tmp_path, "a").resolved

    assert resolved is not None
    assert resolved.plugins == (PluginEntry("ref", "x@m"),)


# --- shadow extends -----------------------------------------------------------------


def test_extends_its_own_name_in_a_local_file_means_the_shared_loadout_it_replaces(tmp_path: Path) -> None:
    loadout(tmp_path, "reviewer.md", "agent: claude", "model: opus", "effort: high", "disable_skills: [a]")
    loadout(tmp_path, "reviewer.local.md", "agent: claude", "extends: reviewer", "model: sonnet", "disable_skills: [b]")

    result = resolve_loadout(tmp_path, "reviewer")
    resolved = result.resolved

    assert resolved is not None
    assert resolved.layer == "local"
    assert resolved.values["model"] == "sonnet"
    assert resolved.values["effort"] == "high"
    assert resolved.values["disable_skills"] == ["a", "b"]
    assert resolved.sources["effort"] == Source("parent", file="reviewer.md", layer="shared", parent="reviewer")
    assert resolved.sources["model"] == Source("file", file="reviewer.local.md", layer="local")
    assert not [f for f in validate_loadouts(load_loadouts(tmp_path)) if f.is_error]


def test_shadow_extends_with_no_shared_file_is_an_error(tmp_path: Path) -> None:
    loadout(tmp_path, "solo.local.md", "agent: claude", "extends: solo")

    assert "no shared loadout" in _messages(_own(tmp_path, "solo"), "error")
    assert not resolve_loadout(tmp_path, "solo").ok


def test_a_shared_loadout_extending_its_own_name_is_a_cycle(tmp_path: Path) -> None:
    loadout(tmp_path, "loop.md", "agent: claude", "extends: loop")

    assert "cycle" in _messages(_own(tmp_path, "loop"), "error")


def test_another_loadout_may_extend_the_name_that_a_local_file_shadows(tmp_path: Path) -> None:
    loadout(tmp_path, "reviewer.md", "agent: claude", "model: opus")
    loadout(tmp_path, "reviewer.local.md", "agent: claude", "model: sonnet")
    loadout(tmp_path, "strict.md", "agent: claude", "extends: reviewer")

    resolved = resolve_loadout(tmp_path, "strict").resolved

    assert resolved is not None
    assert resolved.values["model"] == "sonnet"
    assert resolved.sources["model"] == Source("parent", file="reviewer.local.md", layer="local", parent="reviewer")
    assert "extends" not in _messages(_own(tmp_path, "strict"))


# --- findings -----------------------------------------------------------------------


def test_a_missing_parent_is_an_error_on_the_child(tmp_path: Path) -> None:
    loadout(tmp_path, "child.md", "agent: claude", "extends: ghost")

    assert "'ghost'" in _messages(_own(tmp_path, "child"), "error")
    result = resolve_loadout(tmp_path, "child")
    assert not result.ok
    assert "'ghost'" in _messages(result.findings, "error")


def test_a_cycle_is_an_error_on_every_loadout_in_it_and_the_loadouts_that_lead_into_it(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "extends: b")
    loadout(tmp_path, "b.md", "agent: claude", "extends: c")
    loadout(tmp_path, "c.md", "agent: claude", "extends: a")
    loadout(tmp_path, "d.md", "agent: claude", "extends: a")

    for name in ("a", "b", "c"):
        assert "cycle" in _messages(_own(tmp_path, name), "error")
        assert not resolve_loadout(tmp_path, name).ok
    assert "cycle" not in _messages(_own(tmp_path, "d"))
    assert "has errors" in _messages(_own(tmp_path, "d"), "error")
    assert not resolve_loadout(tmp_path, "d").ok


def test_an_error_in_a_parent_makes_every_descendant_unresolvable_and_says_so(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", "bogus: 1")
    loadout(tmp_path, "mid.md", "agent: claude", "extends: base")
    loadout(tmp_path, "leaf.md", "agent: claude", "extends: mid")

    for name in ("mid", "leaf"):
        result = resolve_loadout(tmp_path, name)
        assert not result.ok
        assert "has errors" in _messages(result.findings, "error")


def test_a_parent_with_only_warnings_does_not_block_the_child(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", body="prose\n")
    loadout(tmp_path, "child.md", "agent: claude", "extends: base")

    assert resolve_loadout(tmp_path, "child").ok


def test_a_shared_loadout_extending_a_local_only_loadout_resolves_with_a_warning(tmp_path: Path) -> None:
    loadout(tmp_path, "mine.local.md", "agent: claude", "model: haiku")
    loadout(tmp_path, "team.md", "agent: claude", "extends: mine")

    result = resolve_loadout(tmp_path, "team")

    assert result.ok
    assert result.resolved is not None
    assert result.resolved.values["model"] == "haiku"
    warning = [f for f in result.findings if f.severity == "warning"]
    assert len(warning) == 1
    assert "local" in warning[0].message
    assert warning[0].file == tmp_path / "team.md"


def test_a_local_loadout_extending_a_local_only_loadout_has_no_warning(tmp_path: Path) -> None:
    loadout(tmp_path, "mine.local.md", "agent: claude")
    loadout(tmp_path, "other.local.md", "agent: claude", "extends: mine")

    assert _own(tmp_path, "other") == ()


def test_the_findings_show_in_the_listing_and_in_validation(tmp_path: Path) -> None:
    loadout(tmp_path, "reviewer.md", "agent: claude", "extends: ghost")
    loadout(tmp_path, "reviewer.local.md", "agent: claude", "extends: reviewer")
    loadout(tmp_path, "ok.md", "agent: claude")

    listing = load_loadouts(tmp_path)
    reviewer = listing.get("reviewer")
    ok = listing.get("ok")

    assert reviewer is not None and ok is not None
    assert reviewer.has_errors
    assert "has errors" in _messages(reviewer.findings, "error")
    assert not ok.has_errors
    all_errors = _messages(validate_loadouts(listing), "error")
    assert "'ghost'" in all_errors
    assert "has errors" in all_errors


def test_a_codex_loadout_warns_per_unsupported_field_it_sets_and_never_errors(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: codex", "output_style: terse", "permission_mode: plan", "model: m")

    found = _own(tmp_path, "a")

    assert [f.severity for f in found] == ["warning", "warning"]
    assert "`output_style`" in found[0].message
    assert "`permission_mode`" in found[1].message


def test_a_claude_loadout_gets_no_unsupported_field_warning(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "output_style: terse", "plugins: [a@b]", "settings: {a: 1}")

    assert _own(tmp_path, "a") == ()


def test_a_codex_loadout_warns_about_an_unsupported_field_it_inherits(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: codex", "output_style: terse")
    loadout(tmp_path, "a.md", "agent: codex", "extends: base", "permission_mode: plan")

    found = _own(tmp_path, "a")

    assert [f.severity for f in found] == ["warning", "warning"]
    assert "`permission_mode`" in found[0].message
    assert "`output_style`" in found[1].message
    assert "inherited from" in found[1].message
    assert "base" in found[1].message


def test_a_field_set_by_both_child_and_parent_is_warned_once(tmp_path: Path) -> None:
    loadout(tmp_path, "base.md", "agent: claude", "output_style: terse")
    loadout(tmp_path, "a.md", "agent: codex", "extends: base", "output_style: loud")

    assert len(_own(tmp_path, "a")) == 1
