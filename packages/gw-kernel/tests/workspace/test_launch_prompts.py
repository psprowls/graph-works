"""The prompt hand-off file of a tab resume (D-016): owner-only from creation, read once, then gone."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from gw_kernel.workspace.launch_prompts import LAUNCH_PROMPTS_DIRNAME, take_prompt_handoff, write_prompt_handoff
from gw_kernel.workspace.launch_snapshots import snapshots_dir
from gw_kernel.workspace.layout import layout_for
from loadouts_io import is_content_hash

TEXT = 'line one\nit\'s "quoted"\n\n  last é'


def test_the_file_holds_the_text_exactly_and_is_owner_only(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)

    path = write_prompt_handoff(layout, TEXT)

    assert path.parent == snapshots_dir(layout) / LAUNCH_PROMPTS_DIRNAME
    assert path.read_bytes() == TEXT.encode("utf-8")
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_two_prompts_get_two_files_and_neither_is_a_snapshot(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)

    first, second = write_prompt_handoff(layout, "a"), write_prompt_handoff(layout, "a")

    assert first != second
    assert not [p for p in snapshots_dir(layout).glob("*.json") if is_content_hash(p.stem)]


def test_taking_reads_the_text_once_and_deletes_the_file(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    path = write_prompt_handoff(layout, TEXT)

    assert take_prompt_handoff(layout, path) == TEXT
    assert not path.exists()
    assert take_prompt_handoff(layout, path) is None


def test_a_file_that_cannot_be_read_as_text_is_none_and_is_still_deleted(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    path = write_prompt_handoff(layout, "x")
    path.write_bytes(b"\xff\xfe\x00bad")

    assert take_prompt_handoff(layout, path) is None
    assert not path.exists()


def test_a_path_outside_the_prompts_folder_is_neither_read_nor_deleted(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    stray = tmp_path / "stray.txt"
    stray.write_text("keep", encoding="utf-8")

    assert take_prompt_handoff(layout, stray) is None
    assert stray.read_text(encoding="utf-8") == "keep"


def test_a_failed_write_leaves_no_file_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = layout_for(tmp_path)

    def refuse(descriptor: int, data: object) -> int:
        raise PermissionError("no")

    monkeypatch.setattr(os, "write", refuse)

    with pytest.raises(PermissionError):
        write_prompt_handoff(layout, "x")

    assert list((snapshots_dir(layout) / LAUNCH_PROMPTS_DIRNAME).iterdir()) == []


def test_an_unreadable_directory_entry_is_none(tmp_path: Path) -> None:
    layout = layout_for(tmp_path)
    folder = snapshots_dir(layout) / LAUNCH_PROMPTS_DIRNAME
    folder.mkdir(parents=True)

    assert take_prompt_handoff(layout, folder / "gone.txt") is None
    assert take_prompt_handoff(layout, folder) is None
