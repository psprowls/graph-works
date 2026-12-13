"""Loadout notes and receipts: one pair per worktree in the cache, atomic, owner-only where private."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from gw_kernel.workspace.layout import layout_for
from gw_kernel.workspace.loadout_notes import (
    LoadoutNote,
    LoadoutNoteError,
    LoadoutReceipt,
    new_note_token,
    notes_dir,
    read_loadout_note,
    read_loadout_receipt,
    remove_loadout_note,
    write_loadout_note,
    write_loadout_receipt,
    write_private_settings,
)

HASH = "a" * 64


def _note(token: str = "t1", loadout: str = "reviewer") -> LoadoutNote:
    return LoadoutNote(loadout=loadout, snapshot_hash=HASH, dispatch_key="work/x:execute", token=token)


def _receipt(token: str | None = "t1", outcome: str = "applied") -> LoadoutReceipt:
    return LoadoutReceipt(token=token, snapshot_hash=HASH, terminal_handle="term_1", outcome=outcome, warnings=("w",))


def _worktree(tmp_path: Path) -> Path:
    path = tmp_path / "wt"
    path.mkdir()
    return path


def test_a_note_round_trips_and_lives_under_the_cache_beside_the_snapshots(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)

    path = write_loadout_note(layout, worktree, _note())

    assert read_loadout_note(layout, worktree) == _note()
    assert path.parent == notes_dir(layout)
    assert layout.cache_dir / "loadouts" in path.parents


def test_a_note_holds_only_the_four_fields(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    path = write_loadout_note(layout, _worktree(tmp_path), _note())
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {
        "version",
        "loadout",
        "snapshot_hash",
        "dispatch_key",
        "token",
    }


def test_the_note_is_keyed_by_the_real_path_of_the_worktree(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    link = tmp_path / "link"
    try:
        link.symlink_to(worktree, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    write_loadout_note(layout, link, _note())
    assert read_loadout_note(layout, worktree) == _note()
    other = tmp_path / "other"
    other.mkdir()
    assert read_loadout_note(layout, other) is None


def test_no_note_reads_as_none_and_a_malformed_one_raises_a_fixed_message(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    assert read_loadout_note(layout, worktree) is None
    path = write_loadout_note(layout, worktree, _note())
    for text in ("{", "[]", json.dumps({"version": 1, "loadout": "x"}), json.dumps({"version": 9})):
        path.write_text(text, encoding="utf-8", newline="\n")
        with pytest.raises(LoadoutNoteError) as caught:
            read_loadout_note(layout, worktree)
        assert text not in str(caught.value)


def test_a_new_note_clears_the_receipt_and_private_settings_of_the_previous_one(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    write_loadout_note(layout, worktree, _note("old"))
    write_loadout_receipt(layout, worktree, _receipt("old"))
    settings = write_private_settings(layout, worktree, {"env": {"K": "v"}})

    write_loadout_note(layout, worktree, _note("new"))

    assert read_loadout_receipt(layout, worktree) is None
    assert not settings.exists()


def test_a_receipt_is_read_only_for_the_token_asked_for(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    write_loadout_receipt(layout, worktree, _receipt("t1"))
    assert read_loadout_receipt(layout, worktree) == _receipt("t1")
    assert read_loadout_receipt(layout, worktree, token="t1") == _receipt("t1")
    assert read_loadout_receipt(layout, worktree, token="t2") is None


def test_a_receipt_may_carry_no_token_for_a_note_that_could_not_be_read(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    write_loadout_receipt(layout, worktree, _receipt(None, "failed"))
    assert read_loadout_receipt(layout, worktree) == _receipt(None, "failed")
    assert read_loadout_receipt(layout, worktree, token="t1") is None


def test_a_malformed_receipt_reads_as_none(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    path = write_loadout_receipt(layout, worktree, _receipt())
    for text in ("{", "[]", json.dumps({"version": 1, "outcome": "applied", "warnings": "no"})):
        path.write_text(text, encoding="utf-8", newline="\n")
        assert read_loadout_receipt(layout, worktree) is None


def test_removing_a_note_removes_its_receipt_and_settings_and_is_idempotent(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    write_loadout_note(layout, worktree, _note())
    write_loadout_receipt(layout, worktree, _receipt())
    settings = write_private_settings(layout, worktree, {})
    assert remove_loadout_note(layout, worktree) is True
    assert read_loadout_note(layout, worktree) is None
    assert read_loadout_receipt(layout, worktree) is None
    assert not settings.exists()
    assert remove_loadout_note(layout, worktree) is False


def test_a_path_that_cannot_hold_a_note_means_there_is_no_note(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    notes_dir(layout).parent.mkdir(parents=True)
    notes_dir(layout).write_text("not a folder", encoding="utf-8", newline="\n")
    assert remove_loadout_note(layout, worktree) is False


def test_a_note_that_is_there_and_cannot_be_deleted_is_an_error(tmp_path: Path) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    path = write_loadout_note(layout, worktree, _note())
    path.unlink()
    path.mkdir()
    with pytest.raises(OSError):
        remove_loadout_note(layout, worktree)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_private_settings_are_owner_only_from_the_moment_they_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = layout_for(tmp_path / "ws")
    worktree = _worktree(tmp_path)
    monkeypatch.setattr(os, "chmod", lambda *a, **k: pytest.fail("chmod after creation"))
    old_umask = os.umask(0)
    try:
        path = write_private_settings(layout, worktree, {"env": {"K": "secret"}})
    finally:
        os.umask(old_umask)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8")) == {"env": {"K": "secret"}}


def test_tokens_are_unique_text() -> None:
    assert new_note_token() != new_note_token()
    assert len(new_note_token()) >= 16
