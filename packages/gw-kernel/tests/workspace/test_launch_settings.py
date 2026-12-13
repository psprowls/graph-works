"""The private settings file of a launch: keyed by the launch snapshot's hash, owner-only from creation."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.launch_settings import launch_settings_path, write_launch_settings
from gw_kernel.workspace.launch_snapshots import snapshots_dir
from gw_kernel.workspace.layout import layout_for
from gw_kernel.workspace.loadout_notes import notes_dir
from loadouts_io import is_content_hash

HASH_A = "a" * 64
HASH_B = "b" * 64


def test_the_path_is_deterministic_and_does_no_io(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)

    path = launch_settings_path(layout, HASH_A)

    assert path == layout.cache_dir / "loadouts" / "settings" / f"{HASH_A}.json"
    assert launch_settings_path(layout, HASH_A) == path
    assert not layout.cache_dir.exists()


def test_the_path_is_per_snapshot_not_per_folder(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    assert launch_settings_path(layout, HASH_A) != launch_settings_path(layout, HASH_B)


def test_a_malformed_hash_is_refused_before_any_path_is_built(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    for bad in ("", "../x", "A" * 64, "a" * 63):
        with pytest.raises(WorkspaceError):
            launch_settings_path(layout, bad)


def test_the_file_holds_the_settings_and_is_owner_only(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)

    path = write_launch_settings(layout, HASH_A, {"env": {"TOKEN": "s3cret"}, "outputStyle": "x"})

    assert path == launch_settings_path(layout, HASH_A)
    assert json.loads(path.read_text(encoding="utf-8")) == {"env": {"TOKEN": "s3cret"}, "outputStyle": "x"}
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_two_hashes_in_one_workspace_keep_separate_files(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    first = write_launch_settings(layout, HASH_A, {"a": 1})
    second = write_launch_settings(layout, HASH_B, {"b": 2})
    assert json.loads(first.read_text(encoding="utf-8")) == {"a": 1}
    assert json.loads(second.read_text(encoding="utf-8")) == {"b": 2}


def test_a_failed_move_leaves_no_temporary_file_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = layout_for(tmp_path)

    def refuse(self: Path, target: object) -> Path:
        raise PermissionError("no")

    monkeypatch.setattr(Path, "replace", refuse)

    with pytest.raises(PermissionError):
        write_launch_settings(layout, HASH_A, {"env": {"A": "b"}})

    assert list(launch_settings_path(layout, HASH_A).parent.iterdir()) == []


def test_the_file_is_never_a_snapshot_and_never_under_the_notes(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    path = write_launch_settings(layout, HASH_A, {"a": 1})
    assert path.parent != snapshots_dir(layout)
    assert notes_dir(layout) not in path.parents
    assert not [p for p in snapshots_dir(layout).glob("*.json") if is_content_hash(p.stem)]
