"""Loadout notes and receipts: how dispatch and the launch wrapper talk about one worktree.

Dispatch leaves a **note** for a worktree; the launch wrapper (`gw-claude`) finds it, applies the loadout
and leaves a **receipt**; dispatch reads the receipt back. All of it lives under
`<cache_dir>/loadouts/notes/`, beside the launch snapshots and never in the worktree, keyed by the
worktree's real path (a hash of it, so the file name is safe on every platform).

Per worktree there are at most three files:

- `<key>.note.json`: the loadout name, snapshot hash, dispatch key and a one-time token. No `env` value.
- `<key>.receipt.json`: the note's token (or `None` when the note could not be read), the snapshot hash,
  the terminal handle, the outcome (`applied` or `failed`) and warnings. A failure's reason is a fixed
  sentence, never a settings value or parser text.
- `<key>.settings.json`: the private settings file `claude` is pointed at. It holds `env` values, so it is
  created owner-only from the start (`tempfile.mkstemp` opens it `0600`; there is no chmod afterwards).

Every write goes to a temporary file in the same folder and is moved into place with `Path.replace`
(atomic on POSIX and Windows). Writing a new note first removes the receipt and private settings the
previous note left, so a receipt never outlives the note it answers; `read_loadout_receipt(token=...)`
also refuses a receipt for any other token.

The public surface, for dispatch and the wrapper: `write_loadout_note`, `remove_loadout_note`,
`read_loadout_note`, `write_loadout_receipt`, `read_loadout_receipt`, `write_private_settings`,
`new_note_token`. A note is found by the worktree's real path alone.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.launch_snapshots import snapshots_dir
from gw_kernel.workspace.layout import WorkspaceLayout

NOTES_DIRNAME = "notes"
NOTE_VERSION = 1
RECEIPT_VERSION = 1
APPLIED = "applied"
FAILED = "failed"


class LoadoutNoteError(WorkspaceError):
    """A note that exists but cannot be used. The message is fixed text: it never quotes the file."""


@dataclass(frozen=True, slots=True)
class LoadoutNote:
    loadout: str
    snapshot_hash: str
    dispatch_key: str
    token: str


@dataclass(frozen=True, slots=True)
class LoadoutReceipt:
    #: The answered note's token; `None` when the note itself could not be read.
    token: str | None
    snapshot_hash: str | None
    terminal_handle: str | None
    outcome: str
    warnings: tuple[str, ...] = ()


def notes_dir(layout: WorkspaceLayout) -> Path:
    """`<cache_dir>/loadouts/notes/`. The folder may not exist."""
    return snapshots_dir(layout) / NOTES_DIRNAME


def new_note_token() -> str:
    """A fresh unguessable token for one note."""
    return secrets.token_hex(16)


def write_loadout_note(layout: WorkspaceLayout, worktree: Path, note: LoadoutNote) -> Path:
    """Replace the note of `worktree`, clearing the receipt and private settings of the previous one.

    Raises `OSError` when the cache folder cannot be written.
    """
    _remove(layout, worktree, note=False)
    data = {
        "version": NOTE_VERSION,
        "loadout": note.loadout,
        "snapshot_hash": note.snapshot_hash,
        "dispatch_key": note.dispatch_key,
        "token": note.token,
    }
    return _write(_path(layout, worktree, "note"), data)


def remove_loadout_note(layout: WorkspaceLayout, worktree: Path) -> bool:
    """Remove the note, receipt and private settings of `worktree`; whether a note was there.

    A path that cannot hold a note counts as no note. A note that is there and cannot be deleted raises
    `OSError`, because the worker would otherwise be launched with the wrong loadout.
    """
    return _remove(layout, worktree, note=True)


def read_loadout_note(layout: WorkspaceLayout, worktree: Path) -> LoadoutNote | None:
    """The note of `worktree`, or `None` when there is none.

    Raises `LoadoutNoteError` (fixed message) for a note that is unreadable or not a note.
    """
    path = _path(layout, worktree, "note")
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        raise LoadoutNoteError("the loadout note could not be read") from None
    data = _json_object(text)
    fields = ("loadout", "snapshot_hash", "dispatch_key", "token")
    if data is None or data.get("version") != NOTE_VERSION or not all(isinstance(data.get(f), str) for f in fields):
        raise LoadoutNoteError("the loadout note is not usable")
    return LoadoutNote(
        loadout=str(data["loadout"]),
        snapshot_hash=str(data["snapshot_hash"]),
        dispatch_key=str(data["dispatch_key"]),
        token=str(data["token"]),
    )


def write_loadout_receipt(layout: WorkspaceLayout, worktree: Path, receipt: LoadoutReceipt) -> Path:
    """Write the receipt of `worktree`, replacing any earlier one. Raises `OSError` when it cannot be written."""
    data = {
        "version": RECEIPT_VERSION,
        "token": receipt.token,
        "snapshot_hash": receipt.snapshot_hash,
        "terminal_handle": receipt.terminal_handle,
        "outcome": receipt.outcome,
        "warnings": list(receipt.warnings),
    }
    return _write(_path(layout, worktree, "receipt"), data)


def read_loadout_receipt(layout: WorkspaceLayout, worktree: Path, token: str | None = None) -> LoadoutReceipt | None:
    """The receipt of `worktree`, or `None`: missing, unreadable, malformed, or (with `token`) for another token."""
    try:
        text = _path(layout, worktree, "receipt").read_text(encoding="utf-8")
    except OSError:
        return None
    data = _json_object(text)
    if data is None or data.get("version") != RECEIPT_VERSION:
        return None
    warnings = data.get("warnings")
    token_found, snapshot_hash, handle = data.get("token"), data.get("snapshot_hash"), data.get("terminal_handle")
    outcome = data.get("outcome")
    if not isinstance(outcome, str) or not isinstance(warnings, list):
        return None
    if not all(item is None or isinstance(item, str) for item in (token_found, snapshot_hash, handle)):
        return None
    if not all(isinstance(item, str) for item in warnings):
        return None
    if token is not None and token_found != token:
        return None
    return LoadoutReceipt(
        token=token_found if isinstance(token_found, str) else None,
        snapshot_hash=snapshot_hash if isinstance(snapshot_hash, str) else None,
        terminal_handle=handle if isinstance(handle, str) else None,
        outcome=outcome,
        warnings=tuple(str(item) for item in warnings),
    )


def write_private_settings(layout: WorkspaceLayout, worktree: Path, settings: Mapping[str, object]) -> Path:
    """Write the settings `claude` is pointed at for `worktree`, owner-only from creation; return the path."""
    return _write(_path(layout, worktree, "settings"), dict(settings))


def _path(layout: WorkspaceLayout, worktree: Path, kind: str) -> Path:
    key = hashlib.sha256(os.path.realpath(worktree).encode("utf-8", "surrogatepass")).hexdigest()
    return notes_dir(layout) / f"{key}.{kind}.json"


def _write(path: Path, data: Mapping[str, object]) -> Path:
    text = json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return path


def _remove(layout: WorkspaceLayout, worktree: Path, *, note: bool) -> bool:
    kinds = ("note", "receipt", "settings") if note else ("receipt", "settings")
    existed = False
    for kind in kinds:
        try:
            _path(layout, worktree, kind).unlink()
            existed = existed or kind == "note"
        except (FileNotFoundError, NotADirectoryError):
            # No file, or a path that cannot hold one (the notes folder is not a folder): there is no note.
            pass
    return existed


def _json_object(text: str) -> dict[str, object] | None:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


__all__ = [
    "APPLIED",
    "FAILED",
    "LoadoutNote",
    "LoadoutNoteError",
    "LoadoutReceipt",
    "new_note_token",
    "notes_dir",
    "read_loadout_note",
    "read_loadout_receipt",
    "remove_loadout_note",
    "write_loadout_note",
    "write_loadout_receipt",
    "write_private_settings",
]
