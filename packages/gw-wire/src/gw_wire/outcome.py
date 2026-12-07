"""What happened to a mutation, read from its projection.

`classify` reads a closed vocabulary of payload keys, each optional:
`conflict`, `refusal`, `refusals`, `rolled_back`, `failures` and
`path_mapping`. One precedence applies, first match wins: conflict, refused,
incomplete-apply, incomplete. `ok` is not read: a proposal decision's is false
for a failed apply as well as for a refusal.

A projection whose keys mean something else must not be passed to `classify`.
A new mutation projection is added to `tests/test_outcome.py`'s parity list
with samples.

The verdicts are envelope reasons (`gw_wire.errors.REASONS`); exit codes and
HTTP statuses stay with each interface.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

Verdict = Literal["conflict", "refused", "incomplete-apply", "incomplete"]


@dataclass(frozen=True, slots=True)
class Outcome:
    verdict: Verdict | None
    """`None`: nothing went wrong."""
    failures: tuple[str, ...]
    """The payload's apply failures, whatever the verdict."""

    @property
    def ok(self) -> bool:
        return self.verdict is None


def classify(
    payload: Mapping[str, Any],
    *,
    refused: bool = False,
    incomplete_apply: bool | None = None,
    targets: Sequence[str] = (),
) -> Outcome:
    """The one verdict on *payload*.

    *refused* adds a refusal the payload keys do not express. *incomplete_apply*,
    when given, replaces the payload's own apply facts. *targets* are requested
    paths that must each appear in `payload["path_mapping"]`.
    """
    failures = tuple(str(failure) for failure in payload.get("failures") or ())
    if incomplete_apply is None:
        incomplete_apply = bool(payload.get("rolled_back")) or bool(failures)
    verdict: Verdict | None = None
    if payload.get("conflict"):
        verdict = "conflict"
    elif refused or payload.get("refusal") is not None or payload.get("refusals"):
        verdict = "refused"
    elif incomplete_apply:
        verdict = "incomplete-apply"
    elif any(target not in payload.get("path_mapping", {}) for target in targets):
        verdict = "incomplete"
    return Outcome(verdict, failures)
