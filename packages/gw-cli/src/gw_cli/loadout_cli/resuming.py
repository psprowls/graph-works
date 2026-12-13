"""Reopening a past conversation with the loadout it was launched with: the steps `gw loadout resume` shares.

The flow is three steps, each reusable on its own: `select_snapshot` (what the text names, as a resolved loadout),
`resume_launch` (that loadout as launch material for a conversation) and then `launching.start_agent` or
`launching.preview_resolution`. Nothing here lists conversations: the agent's own picker does.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

from gw_kernel.workspace.launch_prompts import take_prompt_handoff
from gw_kernel.workspace.launch_snapshots import SnapshotEntry
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadouts import (
    LaunchResolution,
    Overrides,
    run_loadout_find_snapshot,
    run_loadout_preview_launch,
)
from loadouts_io import ResolvedLoadout, render_resume

from gw_cli import exit_codes, json_output
from gw_cli.errors import exit_error
from gw_cli.loadout_cli import launching


def select_snapshot(layout: WorkspaceLayout, text: str, *, write: bool) -> tuple[ResolvedLoadout, tuple[str, ...]]:
    """The loadout `text` names (a name, a hash, or the start of a hash) and any warnings about choosing it.

    A name with a snapshot gives its latest one; a hash is refused when no snapshot has it (D-013) or when more than
    one does. A name with no snapshot resolves the loadout file, and with `write` saves a snapshot of it too.
    """
    found = run_loadout_find_snapshot(layout, text)
    if found.kind == "snapshot":
        assert found.entry is not None
        json_output.diagnostic(_chosen_line(found.entry))
        return found.entry.resolved, ()
    if found.kind == "ambiguous":
        lines = "\n".join(f"  {_describe(entry)}" for entry in found.matches)
        exit_error(
            f"{text!r} starts more than one launch snapshot; give more of the hash:\n{lines}",
            code=exit_codes.AMBIGUOUS,
        )
    if found.kind == "name":
        launch = (
            launching.resolve_for_launch(layout, text, Overrides())
            if write
            else run_loadout_preview_launch(layout, text, Overrides())
        )
        launching.refuse_unresolved(text, launch)
        assert launch.resolved is not None
        warning = f"no launch snapshot of loadout {text!r}; resolved the loadout file ({launch.resolved.content_hash})"
        return launch.resolved, (warning,)
    exit_error(f"no loadout or launch snapshot matches {text!r}", reason="unresolved")


def resume_launch(
    resolved: ResolvedLoadout, conversation: str | None, prompt: str | None, warnings: tuple[str, ...] = ()
) -> LaunchResolution:
    """`resolved` as the launch that reopens `conversation` (or the agent's picker), with `warnings` first."""
    material = render_resume(resolved, conversation, prompt)
    return LaunchResolution(resolved, replace(material, warnings=(*warnings, *material.warnings)), resolved.findings)


def require_prompt_file_alone(conversation: str | None, *, given: bool) -> None:
    """`--prompt-file` is what a new tab runs: it needs a conversation and takes no prompt, preview or tab option."""
    if given:
        exit_error("--prompt-file takes no --prompt, --dry-run, --worktree, --focus or --json", code=2, reason="usage")
    if conversation is None:
        exit_error("--prompt-file needs a conversation", code=2, reason="usage")


def take_prompt(layout: WorkspaceLayout, prompt_file: str) -> str:
    """The prompt the file holds, read once; the file is deleted before this returns, so before the agent starts.

    A file that is missing, cannot be read or is not in this workspace's prompts folder is an error: nothing starts.
    """
    text = take_prompt_handoff(layout, Path(prompt_file))
    if text is None:
        exit_error("the prompt file is missing or cannot be read (it can only be used once); nothing was started")
    return text


def _chosen_line(entry: SnapshotEntry) -> str:
    return f"using launch snapshot {entry.content_hash} of {entry.name}, saved {_when(entry)}"


def _describe(entry: SnapshotEntry) -> str:
    return f"{entry.content_hash}  {entry.name}  saved {_when(entry)}"


def _when(entry: SnapshotEntry) -> str:
    return datetime.fromtimestamp(entry.saved_ns / 1_000_000_000).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
