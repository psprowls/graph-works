"""Launch snapshots: a session keeps the resolved loadout it started with.

A snapshot is the plain-data form of a `ResolvedLoadout` (values and sources, never rendered
arguments, so a rendering fix applies to a resumed session) stored at
`<cache_dir>/loadouts/<content hash>.json`. The content hash is the only key: there is no launch
id, and writing a hash that already exists replaces the file, so of two launches that differ only
in an `env` value the later one is kept. The file holds `env` values and so lives only under the
git-ignored cache directory, with the owner-only mode `tempfile.mkstemp` gives it.

A write goes to a temporary file in the same folder and is moved into place with
`Path.replace` (`os.replace`: atomic on POSIX and Windows), so a reader never sees a partial file.
Nothing here prunes, and no loadout verb calls it except the launch path.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from loadouts_io import ResolvedLoadout, is_content_hash, restore_snapshot, snapshot_data

from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout

SNAPSHOTS_DIRNAME = "loadouts"
#: The fewest hash characters that name a snapshot.
MIN_PREFIX = 8


def snapshots_dir(layout: WorkspaceLayout) -> Path:
    """`<cache_dir>/loadouts/`. The folder may not exist."""
    return layout.cache_dir / SNAPSHOTS_DIRNAME


def write_launch_snapshot(layout: WorkspaceLayout, resolved: ResolvedLoadout) -> Path:
    """Write `resolved` under its content hash, replacing any snapshot of that hash; return the path.

    Raises `WorkspaceError` when `resolved.content_hash` is not a well-formed hash, and `OSError`
    when the cache folder cannot be written.
    """
    path = _snapshot_path(layout, resolved.content_hash)
    text = json.dumps(snapshot_data(resolved), sort_keys=True, indent=2, ensure_ascii=False) + "\n"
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


def read_launch_snapshot(layout: WorkspaceLayout, content_hash: str) -> ResolvedLoadout | None:
    """The resolved loadout stored under `content_hash`, or `None`: missing, unreadable, unparseable
    or not a snapshot, or one whose stored hash is not `content_hash`, all read as "not found". A
    malformed hash is `None` before any path is built.
    """
    if not is_content_hash(content_hash):
        return None
    try:
        text = _snapshot_path(layout, content_hash).read_text(encoding="utf-8")
        restored = restore_snapshot(json.loads(text))
    except (OSError, ValueError, RecursionError):
        return None
    if restored is None or restored.content_hash != content_hash:
        return None
    return restored


@dataclass(frozen=True, slots=True)
class SnapshotEntry:
    """A readable snapshot and when it was saved (the file's modification time, in nanoseconds)."""

    content_hash: str
    name: str
    agent: str
    saved_ns: int
    resolved: ResolvedLoadout


def list_launch_snapshots(layout: WorkspaceLayout) -> list[SnapshotEntry]:
    """Every readable snapshot, by hash. Never writes and never raises.

    Only `<content hash>.json` files directly in the snapshots folder count: the subfolders (`notes/`,
    `settings/`), temporary files, and any file that is not a snapshot or cannot be read are skipped.
    Reading does not change a file's modification time, so it does not change which snapshot is latest.
    """
    folder = snapshots_dir(layout)
    try:
        candidates = sorted(folder.glob("*.json"))
    except OSError:
        return []
    entries: list[SnapshotEntry] = []
    for path in candidates:
        if not is_content_hash(path.stem):
            continue
        resolved = read_launch_snapshot(layout, path.stem)
        if resolved is None:
            continue
        try:
            saved = path.stat().st_mtime_ns
        except OSError:
            continue
        entries.append(SnapshotEntry(path.stem, resolved.name, resolved.agent, saved, resolved))
    return entries


def latest_launch_snapshot(layout: WorkspaceLayout, name: str) -> SnapshotEntry | None:
    """The snapshot of loadout `name` saved last, whoever launched it; a tie is broken by the larger hash."""
    named = [entry for entry in list_launch_snapshots(layout) if entry.name == name]
    return max(named, key=lambda entry: (entry.saved_ns, entry.content_hash), default=None)


def match_snapshot_prefix(layout: WorkspaceLayout, prefix: str) -> list[SnapshotEntry]:
    """Every snapshot whose hash starts with `prefix`: at least 8 lowercase hex characters, else none."""
    if len(prefix) < MIN_PREFIX or not _is_hex(prefix):
        return []
    return [entry for entry in list_launch_snapshots(layout) if entry.content_hash.startswith(prefix)]


def unique_prefix(layout: WorkspaceLayout, content_hash: str, minimum: int = MIN_PREFIX) -> str:
    """The shortest start of `content_hash`, at least `minimum` characters, that no other snapshot's hash shares."""
    others = [entry.content_hash for entry in list_launch_snapshots(layout) if entry.content_hash != content_hash]
    for length in range(minimum, len(content_hash)):
        if not any(other.startswith(content_hash[:length]) for other in others):
            return content_hash[:length]
    return content_hash


def _is_hex(text: str) -> bool:
    return all(char in "0123456789abcdef" for char in text)


def _snapshot_path(layout: WorkspaceLayout, content_hash: str) -> Path:
    if not is_content_hash(content_hash):
        raise WorkspaceError(f"not a content hash: {content_hash!r}")
    return snapshots_dir(layout) / f"{content_hash}.json"


__all__ = [
    "MIN_PREFIX",
    "SNAPSHOTS_DIRNAME",
    "SnapshotEntry",
    "latest_launch_snapshot",
    "list_launch_snapshots",
    "match_snapshot_prefix",
    "read_launch_snapshot",
    "snapshots_dir",
    "unique_prefix",
    "write_launch_snapshot",
]
