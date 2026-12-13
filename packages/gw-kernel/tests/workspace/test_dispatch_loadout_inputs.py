"""Loadout files a rule depends on are dispatch inputs: staleness, writes, projection."""

from __future__ import annotations

from pathlib import Path

import pytest
from gw_kernel.workspace.dispatch_config import (
    apply_dispatch_write,
    check_dispatch_inputs,
    dispatch_document_paths,
    load_dispatch_config,
    plan_dispatch_write,
)
from gw_kernel.workspace.dispatch_projection import build_dispatch_projection
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import layout_for


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _loadout(root: Path, filename: str, **fields: str) -> None:
    body = "".join(f"{key}: {value}\n" for key, value in fields.items())
    _write(root / "loadouts" / filename, f"---\n{body}---\n")


def _workspace(root: Path, *rules: str):
    _write(root / "workspace.yaml", "version: 1\nworkflow_config: dispatch.yaml\n")
    _write(root / "dispatch.yaml", "pipeline:\n  rules:\n" + "".join(f"    - {rule}\n" for rule in rules))
    return layout_for(root)


def _names(config) -> set[str]:
    return {path.name for path in config.source_fingerprints}


def test_a_rule_naming_a_loadout_fingerprints_its_shared_and_local_files_and_parents(tmp_path: Path) -> None:
    _loadout(tmp_path, "base.md", agent="claude")
    _loadout(tmp_path, "fast.md", agent="claude", extends="base")
    _loadout(tmp_path, "unrelated.md", agent="claude")
    config = load_dispatch_config(_workspace(tmp_path, "{match: {}, loadout: fast}"))
    names = _names(config)
    assert {"base.md", "base.local.md", "fast.md", "fast.local.md"} <= names
    assert "unrelated.md" not in names
    assert config.source_fingerprints[tmp_path / "loadouts" / "fast.local.md"] is None
    assert config.source_fingerprints[tmp_path / "loadouts" / "fast.md"] is not None


def test_no_loadout_means_no_loadout_inputs_and_no_folder_needed(tmp_path: Path) -> None:
    config = load_dispatch_config(_workspace(tmp_path, "{match: {}, model: opus}"))
    assert not (tmp_path / "loadouts").exists()
    assert _names(config) == {"workspace.yaml", "workspace.local.yaml", "dispatch.yaml", "dispatch.local.yaml"}


@pytest.mark.parametrize("change", ["edit", "shadow", "remove-parent"])
def test_changing_a_loadout_file_after_reading_is_refused(tmp_path: Path, change: str) -> None:
    _loadout(tmp_path, "base.md", agent="claude")
    _loadout(tmp_path, "fast.md", agent="claude", extends="base")
    config = load_dispatch_config(_workspace(tmp_path, "{match: {}, loadout: fast}"))
    check_dispatch_inputs(config.source_fingerprints)
    if change == "edit":
        _loadout(tmp_path, "fast.md", agent="claude", extends="base", model="haiku")
    elif change == "shadow":
        _loadout(tmp_path, "base.local.md", agent="claude")
    else:
        (tmp_path / "loadouts" / "base.md").unlink()
    with pytest.raises(WorkspaceError, match="configuration changed since reading"):
        check_dispatch_inputs(config.source_fingerprints)


def test_a_planned_write_refuses_a_loadout_changed_in_between(tmp_path: Path) -> None:
    _loadout(tmp_path, "fast.md", agent="claude")
    layout = _workspace(tmp_path, "{match: {}, loadout: fast}")
    document = {"pipeline": {"rules": [{"match": {}, "loadout": "fast", "model": "opus"}]}}
    plan = plan_dispatch_write(layout, layer="shared", document=document)
    assert tmp_path / "loadouts" / "fast.md" in plan.source_fingerprints
    _loadout(tmp_path, "fast.md", agent="claude", model="haiku")
    with pytest.raises(WorkspaceError):
        apply_dispatch_write(plan)


def test_a_planned_write_applies_when_a_rule_names_a_loadout(tmp_path: Path) -> None:
    _loadout(tmp_path, "fast.md", agent="claude")
    layout = _workspace(tmp_path, "{match: {}, loadout: fast}")
    document = {"pipeline": {"rules": [{"match": {}, "loadout": "fast", "model": "opus"}]}}
    apply_dispatch_write(plan_dispatch_write(layout, layer="shared", document=document))
    assert load_dispatch_config(layout).rules[0].fields["model"] == "opus"


def test_the_projection_records_loadout_files(tmp_path: Path) -> None:
    _loadout(tmp_path, "fast.md", agent="claude")
    payload = build_dispatch_projection(_workspace(tmp_path, "{match: {}, loadout: fast}"))
    inputs = payload["_meta"]["dispatch_inputs"]
    assert {"manifest", "manifest_local", "shared", "local"} <= set(inputs)
    assert inputs["loadout:fast.md"]["exists"] is True
    assert inputs["loadout:fast.local.md"] == {
        "path": str(tmp_path / "loadouts" / "fast.local.md"),
        "exists": False,
        "sha256": None,
    }


def test_the_projection_without_a_loadout_keeps_exactly_four_inputs(tmp_path: Path) -> None:
    payload = build_dispatch_projection(_workspace(tmp_path, "{match: {}, model: opus}"))
    assert set(payload["_meta"]["dispatch_inputs"]) == {"manifest", "manifest_local", "shared", "local"}


def test_document_paths_are_found_even_when_a_named_loadout_is_missing(tmp_path: Path) -> None:
    layout = _workspace(tmp_path, "{match: {}, loadout: ghost}")
    with pytest.raises(WorkspaceError):
        load_dispatch_config(layout)
    assert dispatch_document_paths(layout) == (tmp_path / "dispatch.yaml", tmp_path / "dispatch.local.yaml")
