"""The private settings file a launch points `claude --settings` at.

It belongs to the launch snapshot, not to a folder: `<cache_dir>/loadouts/settings/<content hash>.json`.
Two sessions started in one checkout from different loadouts therefore get different files, and a
dispatch note (which is per worktree and deletes its own files) never touches it. It sits in a
subfolder of the snapshots folder, so a scan of the snapshots' top level can never read it as a
snapshot. The file holds `env` values, so it is written owner-only from creation: `tempfile.mkstemp`
creates it `0600` and `Path.replace` moves it into place; there is no chmod afterwards.

`launch_settings_path` does no I/O, so a dry run can name the exact path a real launch would use.
Nothing here prunes.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from loadouts_io import is_content_hash

from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.launch_snapshots import snapshots_dir
from gw_kernel.workspace.layout import WorkspaceLayout

LAUNCH_SETTINGS_DIRNAME = "settings"


def launch_settings_path(layout: WorkspaceLayout, content_hash: str) -> Path:
    """`<cache_dir>/loadouts/settings/<content_hash>.json`; no I/O.

    Raises `WorkspaceError` when `content_hash` is not a well-formed hash.
    """
    if not is_content_hash(content_hash):
        raise WorkspaceError(f"not a content hash: {content_hash!r}")
    return snapshots_dir(layout) / LAUNCH_SETTINGS_DIRNAME / f"{content_hash}.json"


def write_launch_settings(layout: WorkspaceLayout, content_hash: str, settings: Mapping[str, object]) -> Path:
    """Write `settings` for the snapshot `content_hash`, owner-only from creation, replacing any earlier file."""
    path = launch_settings_path(layout, content_hash)
    text = json.dumps(dict(settings), sort_keys=True, indent=2, ensure_ascii=False) + "\n"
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


__all__ = ["LAUNCH_SETTINGS_DIRNAME", "launch_settings_path", "write_launch_settings"]
