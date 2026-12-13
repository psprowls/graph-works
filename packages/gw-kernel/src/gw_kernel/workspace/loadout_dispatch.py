"""What a dispatched worker gets of its loadout: the one place that decides it.

`gw work next`, the orchestrate plan and dispatch all ask `decide_loadout_dispatch`, so they can
never disagree about which parts a worker loses or whether a loadout note may be written. The
decision is separate from the renderer's own warnings on purpose: the renderer describes a
self-launched session, where Codex still honours `env` and `initial_prompt`; a dispatched Codex
worker gets only what `worker-start` carries (model and effort).

- model and effort: through `worker-start`, for Claude and Codex alike.
- plugins, disabled plugins and skills, output style, context scripts, `env` and `settings`: through the
  launch wrapper for a Claude worker; dropped, with a warning, for a Codex worker.
- `initial_prompt`: not used and never warned about: dispatch brings its own brief.
- `permission_mode`: dropped, with a warning, for every worker: Orca decides it.

A Claude worker with no code placement (the workspace root) or in a worktree the wrapper cannot
tie to this workspace keeps model and effort only: no note is written and every wrapper part is
dropped with a warning. No warning carries an `env` value.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loadouts_io import ResolvedLoadout, render_launch
from loadouts_io.fields import is_set

from gw_kernel.workspace.layout import MANIFEST_FILENAME, WorkspaceLayout

#: The parts the launch wrapper delivers to a Claude worker, in report order.
WRAPPER_PARTS: tuple[str, ...] = (
    "plugins",
    "disable_plugins",
    "disable_skills",
    "output_style",
    "context_scripts",
    "env",
    "settings",
)


@dataclass(frozen=True, slots=True)
class LoadoutDispatch:
    """One dispatch's loadout: its identity, what is dropped, whether a note may be written, and why.

    `note` is true only for a Claude worker in a placed worktree the wrapper can reach; it is the
    one fact dispatch needs to decide whether to write or remove a loadout note.
    `dropped` lists the loadout's set parts the worker will not get; `warnings` is every warning
    to show (drops plus the loadout's own rendering warnings), each free of `env` values.
    """

    name: str
    content_hash: str
    agent: str
    dropped: tuple[str, ...]
    warnings: tuple[str, ...]
    note: bool


def decide_loadout_dispatch(resolved: ResolvedLoadout, *, placed: bool, reachable: bool) -> LoadoutDispatch:
    """Decide what a worker dispatched with `resolved` gets. Pure.

    `placed` is whether the item has a code placement (its own worktree); `reachable` is whether
    walking up from that worktree finds this workspace's own manifest first (`workspace_reaches`).
    """
    values = resolved.values
    name = resolved.name
    claude = resolved.agent == "claude"
    set_parts = [part for part in WRAPPER_PARTS if is_set(values.get(part))]
    warnings: list[str] = []
    dropped: list[str] = []
    note = False
    if claude and placed and reachable:
        note = True
        warnings.extend(render_launch(resolved).warnings)
    else:
        if claude:
            reason = (
                "the workspace root is shared with other sessions, so no loadout is applied there"
                if not placed
                else "walking up from the worktree does not reach this workspace's workspace.yaml"
            )
        else:
            reason = f"a {resolved.agent.capitalize()} worker gets only its model and effort"
        for part in set_parts:
            dropped.append(part)
            warnings.append(f"loadout {name!r}: {part} is dropped; {reason}")
        # The renderer's Codex messages describe a self-launched session; the drops above replace them.
        if claude:
            warnings.extend(render_launch(resolved).warnings)
    if is_set(values.get("permission_mode")):
        dropped.append("permission_mode")
        warnings.append(
            f"loadout {name!r}: permission_mode is set but Orca decides it for a dispatched worker; it is dropped"
        )
    return LoadoutDispatch(
        name=name,
        content_hash=resolved.content_hash,
        agent=resolved.agent,
        dropped=tuple(dropped),
        warnings=tuple(warnings),
        note=note,
    )


def workspace_reaches(layout: WorkspaceLayout, worktree: Path) -> bool:
    """Whether the launch wrapper, started in `worktree`, finds this workspace.

    The wrapper takes the nearest `workspace.yaml` at or above its working directory, so this is
    true only when that nearest manifest is this workspace's own (real paths compared). The
    worktree need not exist yet. Reads only the existence of manifests.
    """
    root = layout.root.resolve()
    start = worktree.resolve()
    for folder in (start, *start.parents):
        if (folder / MANIFEST_FILENAME).is_file():
            return folder == root
    return False
