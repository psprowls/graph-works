"""The kernel's adapter over `loadouts-io`: it supplies the loadouts directory, nothing more.

Only the kernel knows where a workspace keeps its loadouts (`<workspace root>/loadouts/`,
beside the manifest, not under the bundle or the config folder). Every function here takes
a `WorkspaceLayout`, derives that directory through `loadouts_dir` and hands it to
`loadouts-io`; the logic stays in `loadouts-io`. One function per verb, so a verb is added
by appending, not by editing a neighbour.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from loadouts_io import (
    Finding,
    LaunchMaterial,
    LoadoutListing,
    Overrides,
    Resolution,
    ResolvedLoadout,
    is_content_hash,
    load_loadouts,
    render_launch,
    resolve_loadout,
    validate_loadouts,
)

from gw_kernel.workspace.launch_snapshots import (
    SnapshotEntry,
    latest_launch_snapshot,
    match_snapshot_prefix,
    read_launch_snapshot,
    write_launch_snapshot,
)
from gw_kernel.workspace.layout import WorkspaceLayout

LOADOUTS_DIRNAME = "loadouts"


def loadouts_dir(layout: WorkspaceLayout) -> Path:
    """`<workspace root>/loadouts/`. The folder may not exist."""
    return layout.root / LOADOUTS_DIRNAME


def run_loadout_list(layout: WorkspaceLayout) -> LoadoutListing:
    """Every loadout of the workspace. Never writes; an absent folder is an empty listing."""
    return load_loadouts(loadouts_dir(layout))


@dataclass(frozen=True, slots=True)
class LoadoutShow:
    """A resolution plus every warning rendering it would give (the launch arguments are not carried)."""

    resolution: Resolution
    rendering_warnings: tuple[str, ...] = ()

    @property
    def resolved(self) -> ResolvedLoadout | None:
        return self.resolution.resolved

    @property
    def findings(self) -> tuple[Finding, ...]:
        return self.resolution.findings

    @property
    def ok(self) -> bool:
        return self.resolution.ok


def run_loadout_show(layout: WorkspaceLayout, name: str, overrides: Overrides | None = None) -> LoadoutShow:
    """Resolve loadout `name` of the workspace. Never writes, never raises for a content reason."""
    resolution = resolve_loadout(loadouts_dir(layout), name, overrides)
    resolved = resolution.resolved
    return LoadoutShow(resolution, () if resolved is None else render_launch(resolved).warnings)


def run_loadout_validate(layout: WorkspaceLayout) -> tuple[Finding, ...]:
    """Every finding of every loadout in both layers, skipped files included. Never writes."""
    return validate_loadouts(load_loadouts(loadouts_dir(layout)))


@dataclass(frozen=True, slots=True)
class LaunchResolution:
    """The outcome of resolving a loadout for a launch.

    `resolved` and `material` are both set, or both `None` when the loadout could not be resolved
    (`findings` then says why and nothing was written). `restored` is true when `resolved` was read
    from the launch snapshot named by the caller's hash rather than resolved from the loadout files.
    """

    resolved: ResolvedLoadout | None
    material: LaunchMaterial | None
    findings: tuple[Finding, ...] = ()
    restored: bool = False

    @property
    def ok(self) -> bool:
        return self.resolved is not None

    @property
    def snapshot_hash(self) -> str | None:
        return None if self.resolved is None else self.resolved.content_hash


def run_loadout_resolve_for_launch(
    layout: WorkspaceLayout,
    name: str,
    overrides: Overrides | None = None,
    snapshot_hash: str | None = None,
) -> LaunchResolution:
    """Resolve loadout `name` for a launch: restore by hash, or resolve, write the snapshot, render.

    With a `snapshot_hash` whose snapshot exists, the loadout files are not read and `name` and
    `overrides` are not consulted: the snapshot already holds the resolved values. A hash whose
    snapshot is missing (or malformed) resolves `name` again, writes the new snapshot and adds a
    warning to the launch material. A loadout that cannot be resolved writes nothing.

    Raises `WorkspaceError` / `OSError` only for a snapshot that cannot be written.
    """
    if snapshot_hash is not None:
        restored = read_launch_snapshot(layout, snapshot_hash)
        if restored is not None:
            return LaunchResolution(restored, render_launch(restored), restored.findings, restored=True)
    resolution = resolve_loadout(loadouts_dir(layout), name, overrides)
    resolved = resolution.resolved
    if resolved is None:
        return LaunchResolution(None, None, resolution.findings)
    write_launch_snapshot(layout, resolved)
    material = render_launch(resolved)
    if snapshot_hash is not None:
        warning = (
            f"launch snapshot {snapshot_hash} was not found; resolved loadout {name!r} again as {resolved.content_hash}"
        )
        material = replace(material, warnings=(*material.warnings, warning))
    return LaunchResolution(resolved, material, resolution.findings)


def run_loadout_preview_launch(
    layout: WorkspaceLayout, name: str, overrides: Overrides | None = None
) -> LaunchResolution:
    """What `run_loadout_resolve_for_launch` would return for `name`, with nothing written (no snapshot)."""
    resolution = resolve_loadout(loadouts_dir(layout), name, overrides)
    resolved = resolution.resolved
    if resolved is None:
        return LaunchResolution(None, None, resolution.findings)
    return LaunchResolution(resolved, render_launch(resolved), resolution.findings)


@dataclass(frozen=True, slots=True)
class SnapshotLookup:
    """What the text given to `resume` names.

    `kind` is `snapshot` (`entry`: the one to resume), `name` (a loadout with no snapshot yet: `name`, to be
    resolved from its file), `ambiguous` (`matches`: every snapshot the start of a hash fits) or `missing`.
    """

    kind: Literal["snapshot", "name", "ambiguous", "missing"]
    entry: SnapshotEntry | None = None
    name: str | None = None
    matches: tuple[SnapshotEntry, ...] = ()


def run_loadout_find_snapshot(layout: WorkspaceLayout, text: str) -> SnapshotLookup:
    """Find what `resume` should reopen from a loadout name, a snapshot hash or the start of one (8+ characters).

    A name wins over a hash: the latest snapshot of that name, or else the loadout file of that name. Never writes
    and does not change which snapshot is latest.
    """
    latest = latest_launch_snapshot(layout, text)
    if latest is not None:
        return SnapshotLookup("snapshot", entry=latest)
    if run_loadout_list(layout).get(text) is not None:
        return SnapshotLookup("name", name=text)
    matches = match_snapshot_prefix(layout, text)
    if len(matches) == 1:
        return SnapshotLookup("snapshot", entry=matches[0])
    if matches:
        return SnapshotLookup("ambiguous", matches=tuple(matches))
    return SnapshotLookup("missing")


__all__ = [
    "LOADOUTS_DIRNAME",
    "LaunchResolution",
    "LoadoutShow",
    "Overrides",
    "SnapshotLookup",
    "is_content_hash",
    "loadouts_dir",
    "run_loadout_find_snapshot",
    "run_loadout_list",
    "run_loadout_preview_launch",
    "run_loadout_resolve_for_launch",
    "run_loadout_show",
    "run_loadout_validate",
]
