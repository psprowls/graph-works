"""The loadout half of `gw-claude`: find the note a dispatch left for a worktree and apply it.

Imported only from inside `claude_launch.apply_loadout`, never at module level there: this module pulls in
gw-kernel and loadouts-io, and `gw-claude` must start plain `claude` whatever happens when they do not import.

Two separate steps:

1. `find_note(layout, worktree)`: where the note is looked for, by the worktree's real path.
2. `apply_note(layout, worktree, note, argv, handle)`: what happens to the arguments once there is a note.

`launch_for_worker` runs both and always returns arguments `claude` can start with: on any failure the
original `argv`, with a receipt that says why. A failure's reason is a fixed sentence. It is never built from
an exception, a settings value or an `env` value: parser and OS error text can quote the value that failed.
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from gw_kernel.workspace.discovery import resolve
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadout_notes import (
    APPLIED,
    FAILED,
    LoadoutNote,
    LoadoutNoteError,
    LoadoutReceipt,
    read_loadout_note,
    write_loadout_receipt,
    write_private_settings,
)
from gw_kernel.workspace.loadouts import run_loadout_resolve_for_launch
from loadouts_io import (
    SettingsArgumentError,
    insert_arguments,
    merge_settings,
    parse_settings_object,
    take_settings_argument,
)


class _Failed(Exception):
    """A loadout that could not be applied. `reason` is fixed text, safe to record."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Applied:
    argv: list[str]
    snapshot_hash: str
    warnings: tuple[str, ...]


def find_note(layout: WorkspaceLayout, worktree: Path) -> LoadoutNote | None:
    """The note left for `worktree`, or `None`. Raises `LoadoutNoteError` for one that cannot be used."""
    return read_loadout_note(layout, worktree)


def apply_note(layout: WorkspaceLayout, worktree: Path, note: LoadoutNote, argv: Sequence[str]) -> Applied:
    """The arguments `claude` starts with under `note`. Raises `_Failed` (fixed reason) when it cannot be applied."""
    launch = run_loadout_resolve_for_launch(layout, note.loadout, None, note.snapshot_hash)
    resolved, material = launch.resolved, launch.material
    if resolved is None or material is None:
        raise _Failed("the loadout could not be resolved")
    if resolved.agent != "claude":
        raise _Failed("the loadout is not for claude")

    try:
        rest, orca_value = take_settings_argument(argv)
    except SettingsArgumentError:
        raise _Failed("Orca's --settings flag has no value") from None
    orca_settings = _read_orca_settings(orca_value)
    merged = merge_settings(orca_settings, material.settings)

    extra: list[str] = []
    for directory in material.plugin_dirs:
        extra.extend(("--plugin-dir", directory))
    if merged or orca_value is not None:
        try:
            private = write_private_settings(layout, worktree, merged)
        except OSError:
            raise _Failed("the private settings file could not be written") from None
        extra.extend(("--settings", str(private)))
    return Applied(insert_arguments(rest, extra), resolved.content_hash, material.warnings)


def launch_for_worker(workspace: Path, worktree: Path, argv: Sequence[str], handle: str) -> list[str]:
    """Find and apply the note for `worktree`; write the receipt; return the arguments to start `claude` with."""
    layout = resolve(workspace=workspace)
    try:
        note = find_note(layout, worktree)
    except LoadoutNoteError:
        _receipt(layout, worktree, LoadoutReceipt(None, None, handle, FAILED, ("the loadout note is not usable",)))
        return list(argv)
    if note is None:
        return list(argv)
    try:
        applied = apply_note(layout, worktree, note, argv)
    except _Failed as failure:
        _receipt(layout, worktree, LoadoutReceipt(note.token, note.snapshot_hash, handle, FAILED, (failure.reason,)))
        return list(argv)
    except Exception:  # anything else: say so without quoting it
        reason = "applying the loadout failed unexpectedly"
        _receipt(layout, worktree, LoadoutReceipt(note.token, note.snapshot_hash, handle, FAILED, (reason,)))
        return list(argv)
    receipt = LoadoutReceipt(note.token, applied.snapshot_hash, handle, APPLIED, applied.warnings)
    _receipt(layout, worktree, receipt)  # a receipt that cannot be written does not stop the loadout
    return applied.argv


def _receipt(layout: WorkspaceLayout, worktree: Path, receipt: LoadoutReceipt) -> None:
    with contextlib.suppress(OSError):
        write_loadout_receipt(layout, worktree, receipt)


def _read_orca_settings(value: str | None) -> dict[str, object]:
    """Orca's `--settings` value (JSON text or a file) as an object; fixed-reason failure when it cannot be read."""
    if value is None:
        return {}
    if value.lstrip().startswith("{"):
        text = value
    else:
        try:
            text = Path(value).read_text(encoding="utf-8")
        except (OSError, ValueError):
            raise _Failed("Orca's --settings file could not be read") from None
    parsed = parse_settings_object(text)
    if parsed is None:
        raise _Failed("Orca's --settings value is not a JSON object")
    return parsed
