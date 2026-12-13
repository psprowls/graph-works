"""Dispatch's side of the loadout receipt: did the worker really get its loadout?

The launch wrapper (`gw-claude`) answers the note dispatch left with a receipt carrying the note's token
and the terminal handle it ran under (`ORCA_TERMINAL_HANDLE`). Dispatch's probe step reads it back and
reports one of two words, never stopping the worker:

- `applied`: a receipt for this attempt's token, from this worker's terminal, recorded success (its
  warnings come along); or the worker gets no note by design (Codex, workspace root, an unreachable
  worktree) and the warnings say which parts were dropped.
- `unconfirmed`: no matching receipt (probably `gw-claude` is not Orca's Claude command), a recorded
  failure (its reason), or a probe that was skipped.

The terminal handle dispatch knows is the `terminal` of `worker-start` (`agentTerminalHandle`). The
Spike recorded the same `term_...` value in both places for a terminal worker; a chat worker's wrapper
sees `structworker_...`. When dispatch has no terminal handle to compare, the token alone matches: it is
unguessable and unique per attempt.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadout_notes import APPLIED as RECEIPT_APPLIED
from gw_kernel.workspace.loadout_notes import FAILED as RECEIPT_FAILED
from gw_kernel.workspace.loadout_notes import LoadoutReceipt, read_loadout_receipt

APPLIED = "applied"
UNCONFIRMED = "unconfirmed"
OUTCOMES = (APPLIED, UNCONFIRMED)

NOT_CHECKED = "not checked: the submission probe was skipped"
NO_RECEIPT = "no receipt: gw-claude is probably not set as Orca's Claude command"
OTHER_TERMINAL = "a receipt answered this note from another terminal, not this worker's"
NO_TOKEN = "the attempt journaled no note token to look for"


@dataclass(frozen=True, slots=True)
class LoadoutOutcome:
    """What dispatch reports about the loadout: `applied` or `unconfirmed`, why, and warnings to show."""

    outcome: str
    detail: str | None = None
    warnings: tuple[str, ...] = ()

    def journal(self) -> dict[str, Any]:
        return {"outcome": self.outcome, "detail": self.detail, "warnings": list(self.warnings)}


def valid_journal_outcome(value: object) -> bool:
    """Whether `value` is a journaled outcome: the shape `LoadoutOutcome.journal` writes."""
    if not isinstance(value, Mapping) or set(value) != {"outcome", "detail", "warnings"}:
        return False
    warnings = value["warnings"]
    return (
        value["outcome"] in OUTCOMES
        and (value["detail"] is None or isinstance(value["detail"], str))
        and isinstance(warnings, list)
        and all(isinstance(item, str) for item in warnings)
    )


def outcome_from_journal(value: object) -> LoadoutOutcome | None:
    """The outcome a probe step journaled, or `None` (none journaled, or not a valid one)."""
    if not valid_journal_outcome(value):
        return None
    assert isinstance(value, Mapping)
    return LoadoutOutcome(str(value["outcome"]), value["detail"], tuple(value["warnings"]))


def report(
    layout: WorkspaceLayout,
    journaled: Mapping[str, Any] | None,
    worktree: Path,
    terminal: str | None,
    *,
    probed: bool,
    seconds: float,
    sleep: Callable[[float], None],
    reads: int = 1,
) -> LoadoutOutcome | None:
    """The outcome for an attempt whose journaled loadout is `journaled`; `None` when it has no loadout.

    `probed` is whether the probe step ran at all. At most `reads` reads of the receipt are made, with
    `seconds` slept between consecutive reads; the caller sizes `reads` so the sleeps stay within the wait
    the probe step has left.
    """
    if journaled is None:
        return None
    if not journaled["note"]:
        return LoadoutOutcome(APPLIED, None, tuple(journaled.get("warnings", ())))
    token = journaled["token"]
    if token is None:
        return LoadoutOutcome(UNCONFIRMED, NO_TOKEN)
    if not probed:
        return LoadoutOutcome(UNCONFIRMED, NOT_CHECKED)
    found = None
    for read in range(max(reads, 1)):
        if read:
            sleep(seconds)
        found = read_loadout_receipt(layout, worktree, token=token)
        if found is not None:
            break
    if found is None:
        return LoadoutOutcome(UNCONFIRMED, NO_RECEIPT)
    return _judge(found, terminal)


def _judge(found: LoadoutReceipt, terminal: str | None) -> LoadoutOutcome:
    if terminal is not None and found.terminal_handle != terminal:
        return LoadoutOutcome(UNCONFIRMED, OTHER_TERMINAL)
    if found.outcome == RECEIPT_APPLIED:
        return LoadoutOutcome(APPLIED, None, found.warnings)
    if found.outcome == RECEIPT_FAILED:
        reason = found.warnings[0] if found.warnings else "no reason recorded"
        return LoadoutOutcome(UNCONFIRMED, f"gw-claude could not apply the loadout: {reason}", found.warnings[1:])
    return LoadoutOutcome(UNCONFIRMED, "the receipt records an outcome dispatch does not know")
