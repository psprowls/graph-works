"""The file that hands a resume's prompt to the new Orca terminal that runs it (D-016).

A prompt is new text the snapshot does not hold, and it must not appear in any command gw gives to Orca. It travels in
`<cache_dir>/loadouts/prompts/<random>.txt` instead. The file is owner-only from creation (`tempfile.mkstemp` makes it
`0600`; there is no chmod afterwards), it sits in a subfolder of the snapshots folder so a scan of snapshots never reads
it, the terminal's session start reads it once and deletes it before the agent starts, and the caller deletes it when
the terminal cannot be opened. Nothing here prunes.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path

from gw_kernel.workspace.launch_snapshots import snapshots_dir
from gw_kernel.workspace.layout import WorkspaceLayout

LAUNCH_PROMPTS_DIRNAME = "prompts"


def prompts_dir(layout: WorkspaceLayout) -> Path:
    """`<cache_dir>/loadouts/prompts`; no I/O."""
    return snapshots_dir(layout) / LAUNCH_PROMPTS_DIRNAME


def write_prompt_handoff(layout: WorkspaceLayout, text: str) -> Path:
    """Save `text` exactly as given in a new owner-only file under the prompts folder; return its path."""
    folder = prompts_dir(layout)
    folder.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=folder, prefix="prompt-", suffix=".txt")
    path = Path(name)
    try:
        try:
            data = memoryview(text.encode("utf-8"))
            while data:
                data = data[os.write(descriptor, data) :]
        finally:
            os.close(descriptor)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def take_prompt_handoff(layout: WorkspaceLayout, path: Path) -> str | None:
    """Read the prompt in `path` once and delete the file; `None` when it is missing, unreadable or not a prompt file.

    Only a file directly inside this workspace's prompts folder is read or deleted. An unreadable file is deleted too,
    so a second run is refused the same way a missing one is.
    """
    if path.parent.resolve() != prompts_dir(layout).resolve():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    finally:
        with contextlib.suppress(OSError):
            path.unlink()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


__all__ = ["LAUNCH_PROMPTS_DIRNAME", "prompts_dir", "take_prompt_handoff", "write_prompt_handoff"]
