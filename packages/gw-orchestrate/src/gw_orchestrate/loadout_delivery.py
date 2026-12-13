"""Dispatch's side of a loadout: leave, replace or remove the loadout note for one worktree.

The one small surface dispatch calls to leave, replace or remove a note, for a fresh dispatch, a retry
and a reroute alike.

`deliver` decides what the worker gets (`decide_loadout_dispatch`, with the real worktree), writes the
launch snapshot and then the note when a note may be written, and removes the note otherwise. It is
called with the key's execution lock held, after the existing-Task lookup and before an attempt is
journaled or a Task created, so a failure here stops dispatch with nothing journaled and no Orca call.

What it hands back for the journal (`Delivery.journal`, stored in the attempt's `encode` step result under
`"loadout"`) is the loadout's name, content hash, the note's token (`None` when no note was written) and
whether a note was written. Never an `env` value. `journaled_loadout(attempt)` reads it back.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadout_dispatch import decide_loadout_dispatch, workspace_reaches
from gw_kernel.workspace.loadout_notes import (
    LoadoutNote,
    new_note_token,
    remove_loadout_note,
    write_loadout_note,
)
from gw_kernel.workspace.loadouts import is_content_hash, run_loadout_resolve_for_launch

from gw_orchestrate import dispatch_record as dr

_TOKEN = re.compile(r"[0-9a-f]{32}")


class LoadoutDeliveryError(Exception):
    """The note could not be written or removed, or the loadout cannot be resolved. Stops dispatch."""


class LoadoutChanged(LoadoutDeliveryError):
    """A fresh dispatch's loadout no longer resolves to the content hash its plan recorded: replan."""


@dataclass(frozen=True, slots=True)
class Delivery:
    """What delivering a loadout left behind: the journal entry (`None` for no loadout) and warnings to show."""

    journal: dict[str, Any] | None
    warnings: tuple[str, ...] = ()


def deliver(
    layout: WorkspaceLayout,
    *,
    key: str,
    worktree: Path,
    placed: bool,
    loadout: Mapping[str, Any] | None,
    use_snapshot: bool = False,
) -> Delivery:
    """Write, replace or remove the note of `worktree` for a dispatch of `key` with `loadout`.

    `loadout` is `{"name", "content_hash"}` or `None` (a dispatch with no loadout removes the note).
    A fresh dispatch (`use_snapshot=False`) resolves the loadout file and raises `LoadoutChanged` when it
    no longer hashes as planned. A retry (`use_snapshot=True`) restores the launch snapshot named by the
    hash, even when the file has changed since, and falls back to the file with a warning when the snapshot
    is gone. `placed` is whether the item has a code placement (its own worktree).
    """
    try:
        return _deliver(layout, key, worktree, placed, loadout, use_snapshot)
    except (OSError, WorkspaceError) as exc:
        raise LoadoutDeliveryError(f"cannot leave the loadout note for {worktree}: {exc}") from exc


def _deliver(
    layout: WorkspaceLayout,
    key: str,
    worktree: Path,
    placed: bool,
    loadout: Mapping[str, Any] | None,
    use_snapshot: bool,
) -> Delivery:
    if loadout is None:
        remove_loadout_note(layout, worktree)
        return Delivery(None)
    name, planned_hash = loadout["name"], loadout["content_hash"]
    resolution = run_loadout_resolve_for_launch(layout, name, None, planned_hash if use_snapshot else None)
    resolved = resolution.resolved
    if resolved is None:
        if use_snapshot:
            raise LoadoutDeliveryError(f"loadout {name!r} has neither its launch snapshot nor a resolvable file")
        raise LoadoutChanged(f"loadout {name!r} no longer resolves since this plan was made; replan")
    if not use_snapshot and resolved.content_hash != planned_hash:
        raise LoadoutChanged(f"loadout {name!r} changed since this plan was made; replan")
    reachable = placed and workspace_reaches(layout, worktree)
    decision = decide_loadout_dispatch(resolved, placed=placed, reachable=reachable)
    warnings = list(decision.warnings)
    if resolution.material is not None:
        warnings.extend(w for w in resolution.material.warnings if w not in warnings)
    token: str | None = None
    if decision.note:
        token = new_note_token()
        write_loadout_note(layout, worktree, LoadoutNote(name, resolved.content_hash, key, token))
    else:
        remove_loadout_note(layout, worktree)
    journal: dict[str, Any] = {
        "name": name,
        "content_hash": resolved.content_hash,
        "token": token,
        "note": decision.note,
    }
    if not decision.note and warnings:
        # A worker with no note never gets a receipt: the probe step's report says which parts it lost.
        journal["warnings"] = list(warnings)
    return Delivery(journal, tuple(warnings))


def journaled_loadout(attempt: dr.Attempt) -> Mapping[str, Any] | None:
    """The loadout entry an attempt journaled (`name`, `content_hash`, `token`, `note`), or `None`.

    Attempts journaled before loadouts existed, and dispatches with no loadout, have none. The receipt
    check reads `token` from here; a retry or reroute reads `name` and `content_hash`.
    """
    encoded = attempt.steps.get("encode")
    entry = (encoded.result or {}).get("loadout") if encoded is not None else None
    return entry if isinstance(entry, Mapping) else None


def valid_journal_loadout(value: object) -> bool:
    """Whether `value` is a journaled loadout entry: the shape `deliver` writes."""
    required = {"name", "content_hash", "token", "note"}
    if not isinstance(value, Mapping) or not required <= set(value) <= required | {"warnings"}:
        return False
    warnings = value.get("warnings", [])
    token = value["token"]
    return (
        isinstance(warnings, list)
        and all(isinstance(item, str) for item in warnings)
        and isinstance(value["name"], str)
        and isinstance(value["content_hash"], str)
        and is_content_hash(value["content_hash"])
        and type(value["note"]) is bool
        and (token is None or (isinstance(token, str) and _TOKEN.fullmatch(token) is not None))
    )
