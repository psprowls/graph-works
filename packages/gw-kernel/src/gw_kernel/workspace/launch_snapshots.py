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
from pathlib import Path

from loadouts_io import ResolvedLoadout, is_content_hash, restore_snapshot, snapshot_data

from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout

SNAPSHOTS_DIRNAME = "loadouts"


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


def _snapshot_path(layout: WorkspaceLayout, content_hash: str) -> Path:
    if not is_content_hash(content_hash):
        raise WorkspaceError(f"not a content hash: {content_hash!r}")
    return snapshots_dir(layout) / f"{content_hash}.json"


__all__ = ["SNAPSHOTS_DIRNAME", "read_launch_snapshot", "snapshots_dir", "write_launch_snapshot"]
