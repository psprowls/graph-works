"""Per-field rules: plugin entry forms, shapes, the plugin-dirs ban and validation."""

from __future__ import annotations

from pathlib import Path

from loadout_files import loadout
from loadouts_io import load_loadouts, validate_loadouts


def only(folder: Path, name: str = "x"):
    item = load_loadouts(folder).get(name)
    assert item is not None
    return item


def errors(item) -> list[str]:
    return [f.message for f in item.findings if f.is_error]


def test_a_ref_and_a_path_are_both_accepted_and_classified(tmp_path: Path):
    loadout(
        tmp_path, "x.md", "agent: claude", "plugins:", "  - superpowers@official", "  - ./tools/mine", "  - /abs/plug"
    )

    item = only(tmp_path)

    assert item.findings == ()
    kinds = [(p.kind, p.value) for p in item.plugins]
    assert kinds == [("ref", "superpowers@official"), ("path", "./tools/mine"), ("path", "/abs/plug")]


def test_a_relative_plugin_path_resolves_against_the_declaring_file_folder(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "plugins:", "  - ./tools/mine", "  - ../sibling", "  - /abs/plug")

    paths = [p.path for p in only(tmp_path).plugins]

    assert paths == [tmp_path / "tools" / "mine", tmp_path.parent / "sibling", Path("/abs/plug")]
    assert all(p is not None and p.is_absolute() for p in paths)


def test_a_ref_has_no_resolved_path(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "plugins: [a@b]")

    assert only(tmp_path).plugins[0].path is None


def test_a_plugin_entry_of_neither_form_is_an_error(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "plugins:", "  - justaname", "  - 5", "  - ''")

    item = only(tmp_path)

    assert len(errors(item)) == 3
    assert all("plugins" in m for m in errors(item))
    assert item.plugins == ()


def test_wrong_shapes_are_error_findings_not_exceptions(tmp_path: Path):
    loadout(
        tmp_path,
        "x.md",
        "agent: claude",
        "plugins: a@b",
        "disable_plugins: {a: b}",
        "disable_skills: 3",
        "context_scripts: run.sh",
        "env: [A, B]",
        "settings: nope",
    )

    item = only(tmp_path)

    assert len(errors(item)) == 6
    for field in ("plugins", "disable_plugins", "disable_skills", "context_scripts", "env", "settings"):
        assert any(field in m for m in errors(item)), field


def test_a_list_field_with_a_non_string_item_is_an_error(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "disable_skills: [ok, 3]", "context_scripts: [[a]]")

    assert len(errors(only(tmp_path))) == 2


def test_env_must_be_a_mapping_of_names_to_values(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "env:", "  A: one", "  B: 2", "  C: true")

    assert only(tmp_path).findings == ()


def test_env_with_a_nested_value_is_an_error(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "env:", "  A: {b: c}")

    assert len(errors(only(tmp_path))) == 1


def test_env_with_a_null_value_is_an_error(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "env:", "  A:")

    assert len(errors(only(tmp_path))) == 1


def test_env_with_a_date_value_is_an_error(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "env:", "  A: 2024-01-01")

    assert len(errors(only(tmp_path))) == 1


def test_settings_with_a_non_string_key_at_any_depth_is_an_error(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "settings:", "  1: x", "  a: b")
    loadout(tmp_path, "y.md", "agent: claude", "settings:", "  a:", "    - 2: x")

    assert len(errors(only(tmp_path, "x"))) == 1
    assert len(errors(only(tmp_path, "y"))) == 1


def test_settings_with_a_date_value_is_an_error(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "settings:", "  d: 2024-01-01")

    assert len(errors(only(tmp_path))) == 1


def test_settings_of_json_native_values_is_accepted(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "settings:", "  a: [1, 2.5, true, null, s]", "  b: {c: d}")

    assert only(tmp_path).findings == ()


def test_plugin_dirs_in_env_or_settings_is_an_error(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "env:", "  CLAUDE_CODE_PLUGIN_DIRS: /a")
    loadout(tmp_path, "y.md", "agent: claude", "settings:", "  env:", "    CLAUDE_CODE_PLUGIN_DIRS: /a")
    loadout(tmp_path, "z.md", "agent: claude", "settings:", "  CLAUDE_CODE_PLUGIN_DIRS: /a")

    for name in ("x", "y", "z"):
        assert any("CLAUDE_CODE_PLUGIN_DIRS" in m for m in errors(only(tmp_path, name))), name


def test_string_fields_must_be_strings(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "model: 5", "effort: [a]", "label: 3", "icon: {a: b}", "color: 1")

    item = only(tmp_path)

    assert len(errors(item)) == 5
    assert item.label is None


def test_string_fields_are_not_otherwise_checked(tmp_path: Path):
    loadout(tmp_path, "x.md", "agent: claude", "model: anything-goes", "effort: ludicrous", "color: '#zzz'", "icon: ''")

    assert only(tmp_path).findings == ()


def test_validate_gathers_every_finding_in_both_layers_and_skipped_files(tmp_path: Path):
    loadout(tmp_path, "a.md", "agent: nope")
    loadout(tmp_path, "a.local.md", "agent: claude", "plugins: [bad]")
    loadout(tmp_path, "b.md", "agent: claude", body="prose")
    loadout(tmp_path, "Bad Name.md", "agent: claude")

    findings = validate_loadouts(load_loadouts(tmp_path))

    files = [f.file.name for f in findings]
    assert sorted(files) == ["Bad Name.md", "a.local.md", "a.md", "b.md"]
    assert sum(f.is_error for f in findings) == 2
