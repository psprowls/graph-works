"""Launch snapshots: written atomically under the cache, found by content hash, never raising on read."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.launch_snapshots import (
    read_launch_snapshot,
    snapshots_dir,
    write_launch_snapshot,
)
from gw_kernel.workspace.layout import layout_for
from gw_kernel.workspace.loadouts import run_loadout_list, run_loadout_show, run_loadout_validate
from loadouts_io import Overrides, ResolvedLoadout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _resolved(tmp_path: Path, *lines: str, overrides: Overrides | None = None) -> ResolvedLoadout:
    layout = layout_for(tmp_path)
    front = "".join(f"{line}\n" for line in lines)
    _write(tmp_path / "loadouts" / "reviewer.md", f"---\nagent: claude\n{front}---\n")
    resolved = run_loadout_show(layout, "reviewer", overrides).resolved
    assert resolved is not None
    return resolved


def test_a_written_snapshot_is_found_by_hash_and_equals_the_original(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    resolved = _resolved(tmp_path, "model: opus", "plugins:", "  - x@m", "  - ./p", "env:", "  K: v")

    path = write_launch_snapshot(layout, resolved)

    assert path == layout.cache_dir / "loadouts" / f"{resolved.content_hash}.json"
    assert read_launch_snapshot(layout, resolved.content_hash) == resolved


def test_the_snapshot_holds_env_values_and_lives_only_under_the_cache_dir(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    resolved = _resolved(tmp_path, "env:", "  TOKEN: s3cret")

    path = write_launch_snapshot(layout, resolved)

    assert json.loads(path.read_text(encoding="utf-8"))["values"]["env"] == {"TOKEN": "s3cret"}
    assert layout.cache_dir in path.parents
    written = {item for item in tmp_path.rglob("*") if item.is_file()}
    assert written == {tmp_path / "loadouts" / "reviewer.md", path}


def test_the_snapshot_goes_under_a_relocated_cache_dir(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    moved = type(layout)(
        root=layout.root,
        config_dir=layout.config_dir,
        cache_dir=tmp_path / "elsewhere",
        bundle_dir=layout.bundle_dir,
        worktrees_dir=layout.worktrees_dir,
        repo_root=layout.repo_root,
    )
    resolved = _resolved(tmp_path, "model: opus")

    assert write_launch_snapshot(moved, resolved).parent == tmp_path / "elsewhere" / "loadouts"
    assert not snapshots_dir(layout).exists()


def test_a_snapshot_whose_hash_exists_replaces_it(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    first = _resolved(tmp_path, "env:", "  TOKEN: one")
    second = _resolved(tmp_path, "env:", "  TOKEN: two")
    assert first.content_hash == second.content_hash

    write_launch_snapshot(layout, first)
    write_launch_snapshot(layout, second)

    assert read_launch_snapshot(layout, first.content_hash) == second
    assert [item.name for item in snapshots_dir(layout).iterdir()] == [f"{first.content_hash}.json"]


def test_a_failed_write_leaves_no_partial_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = layout_for(tmp_path)
    resolved = _resolved(tmp_path, "model: opus")

    def boom(self: Path, target: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        write_launch_snapshot(layout, resolved)

    assert list(snapshots_dir(layout).iterdir()) == []
    assert read_launch_snapshot(layout, resolved.content_hash) is None


def test_a_snapshot_stored_under_another_hash_is_not_found(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    resolved = _resolved(tmp_path, "model: opus")
    written = write_launch_snapshot(layout, resolved)
    swapped = "2" * 64
    (snapshots_dir(layout) / f"{swapped}.json").write_bytes(written.read_bytes())

    assert read_launch_snapshot(layout, swapped) is None
    assert read_launch_snapshot(layout, resolved.content_hash) == resolved


def test_a_missing_snapshot_is_not_found(tmp_path: Path) -> None:
    assert read_launch_snapshot(layout_for(tmp_path), "0" * 64) is None


@pytest.mark.parametrize("content", ["", "{not json", "[]", '{"version": 1}', "\x00", "[" * 100000])
def test_a_snapshot_that_cannot_be_parsed_is_not_found(tmp_path: Path, content: str) -> None:
    layout = layout_for(tmp_path)
    _write(snapshots_dir(layout) / f"{'1' * 64}.json", content)

    assert read_launch_snapshot(layout, "1" * 64) is None


def test_a_snapshot_that_is_a_directory_is_not_found(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    (snapshots_dir(layout) / f"{'2' * 64}.json").mkdir(parents=True)

    assert read_launch_snapshot(layout, "2" * 64) is None


@pytest.mark.parametrize("bad", ["", "abc", "../" + "0" * 61, "0" * 63, "0" * 65, "A" * 64, "0" * 63 + "/", "..\\x"])
def test_a_malformed_hash_is_refused_before_any_path_is_built(tmp_path: Path, bad: str) -> None:
    layout = layout_for(tmp_path)

    assert read_launch_snapshot(layout, bad) is None
    assert not snapshots_dir(layout).exists()


def test_writing_refuses_a_resolved_loadout_with_a_malformed_hash(tmp_path: Path) -> None:
    import dataclasses

    layout = layout_for(tmp_path)
    resolved = dataclasses.replace(_resolved(tmp_path, "model: opus"), content_hash="../x")

    with pytest.raises(WorkspaceError):
        write_launch_snapshot(layout, resolved)

    assert not snapshots_dir(layout).exists()


def test_the_read_verbs_create_no_file_under_the_cache(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    _resolved(tmp_path, "model: opus")

    run_loadout_list(layout)
    run_loadout_show(layout, "reviewer")
    run_loadout_validate(layout)

    assert not layout.cache_dir.exists()
