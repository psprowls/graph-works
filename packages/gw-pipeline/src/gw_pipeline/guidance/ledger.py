"""What guidance and the Epic brief share about ledger decisions.

One copy of the rule (feature-guidance-ledger-decisions, D-001 and D-002):
which ledgers bind an item, which of their answered decisions apply to it, and
the stages at which the `epic_brief` carried-context slot (`gw_work.epic_brief`)
already carries the nearest epic's decisions. It lives here, not beside the
brief, because `guidance` sits below `work` in the layer contract.

Nothing here raises for a content reason or a read failure: a ledger that
cannot be read is dropped alone, with a warning naming it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from work_tracker_okf import decisions as _decisions
from work_tracker_okf.decisions import Decision, LedgerParse, ledger_ref, prose_block
from work_tracker_okf.items import WorkItem
from work_tracker_okf.pipeline import DESIGN, EXECUTE, PLAN

from gw_pipeline.guidance.render import Candidate, GuidanceEntry, ledger_block, page_heading

__all__ = [
    "EPIC_BRIEF_STAGES",
    "EPIC_TYPES",
    "LEDGER_SOFT_CAP",
    "LEDGER_SOFT_CAP_WARNING",
    "MISSING_ANSWER_WARNING",
    "Applicable",
    "ApplicableDecision",
    "applicable_decisions",
    "applies",
    "covered_epic",
    "ledger_candidates",
]

EPIC_TYPES: Final = frozenset({"Epic", "Release"})
#: The stages the `epic_brief` slot runs at. Guidance skips the nearest epic's
#: ledger exactly at these, so each of its decisions arrives by one route.
EPIC_BRIEF_STAGES: Final = frozenset({DESIGN, PLAN, EXECUTE})
#: Over this many tokens (entries plus their ledger headings) the ledger part
#: is still sent whole, with one warning. Not the Epic brief's `SOFT_CAP`,
#: which measures a whole brief, siblings included.
LEDGER_SOFT_CAP: Final = 4000
LEDGER_SOFT_CAP_WARNING: Final = (
    "ledger decisions: {tokens} tokens, over the {cap}-token soft cap; sent whole (scope or prune the ledger)"
)
MISSING_ANSWER_WARNING: Final = "answered ledger entries with no **Answer:** paragraph, skipped: {count}"

#: A token counter that answers `None` once counting has failed.
type Count = Callable[[str], int | None]


def covered_epic(items: Sequence[WorkItem], item: WorkItem) -> WorkItem | None:
    """The nearest ancestor of *item* typed Epic or Release, or None. `ancestor_paths` is root-first."""
    index = {other.path: other for other in items}
    for path in reversed(item.ancestor_paths):
        ancestor = index.get(path)
        if ancestor is not None and ancestor.type in EPIC_TYPES:
            return ancestor
    return None


def _name(entry: str) -> str:
    return entry.strip().strip("/").removesuffix(".md").rstrip("/").rsplit("/", 1)[-1]


def applies(decision: Decision, item: WorkItem) -> bool:
    """Unscoped decisions apply to every item; a scoped one when any `affects`
    entry ends in the item's own name, whatever path precedes it (D-002)."""
    if not decision.affects:
        return True
    name = _name(item.path)
    return any(_name(entry) == name for entry in decision.affects)


@dataclass(frozen=True, slots=True)
class ApplicableDecision:
    decision: Decision
    answer: str  # the Answer paragraph, as written


@dataclass(frozen=True, slots=True)
class Applicable:
    decisions: tuple[ApplicableDecision, ...]  # in ledger order
    missing: int  # applicable answered decisions skipped for having no Answer paragraph


def applicable_decisions(parsed: LedgerParse, item: WorkItem) -> Applicable:
    """The answered decisions of *parsed* that apply to *item*, each with its
    answer, and how many of those that apply had no Answer paragraph."""
    chosen: list[ApplicableDecision] = []
    missing = 0
    for decision in parsed.entries:
        if decision.status != "answered" or not applies(decision, item):
            continue
        answer = prose_block(decision, "Answer")
        if not answer:
            missing += 1
            continue
        chosen.append(ApplicableDecision(decision, answer))
    return Applicable(tuple(chosen), missing)


def _owners(items: Sequence[WorkItem], item: WorkItem, stage: str) -> dict[str, str]:
    """Ledger owner -> relation: own first, then ancestors nearest to furthest.
    The nearest epic is left out at the stages the Epic brief covers."""
    covered = covered_epic(items, item) if stage in EPIC_BRIEF_STAGES else None
    owners = {item.path: "own ledger"}
    for ancestor in reversed(item.ancestor_paths):
        if covered is None or ancestor != covered.path:
            owners.setdefault(ancestor, "ancestor ledger")
    return owners


def ledger_candidates(
    bundle_root: Path, items: Sequence[WorkItem], item: WorkItem, *, stage: str, count: Count
) -> tuple[list[Candidate], tuple[str, ...]]:
    """Every answered decision that binds *item* at *stage*, Answer paragraph only, never cut.

    Read from the item's own ledger and its ancestors' (`_owners`). A ledger
    that cannot be read is dropped alone and named; one that is not UTF-8
    keeps its recovered entries; every parser warning is surfaced, prefixed
    with its ledger. A missing ledger is not a failure. *count* sizes each
    entry; when any count is unknown the size check is skipped.
    """
    titles = {other.path: other.title for other in items}
    candidates: list[Candidate] = []
    warnings: list[str] = []
    missing = 0
    sizes: list[int | None] = []
    for owner, relation in _owners(items, item, stage).items():
        ref = ledger_ref(owner)
        try:
            parsed = _decisions.load(ref.path(bundle_root))
        except OSError as exc:
            warnings.append(f"decision ledger {ref.resource} unreadable: {exc}; its decisions skipped")
            continue
        warnings.extend(f"decision ledger {ref.resource}: {warning}" for warning in parsed.warnings)
        applicable = applicable_decisions(parsed, item)
        missing += applicable.missing
        if not applicable.decisions:
            continue
        group = page_heading(titles.get(owner) or owner, ref.resource)
        sizes.append(count(group))
        for chosen in applicable.decisions:
            text = ledger_block(chosen.decision.id, chosen.decision.question, chosen.answer)
            tokens = count(text)
            sizes.append(tokens)
            candidates.append(
                Candidate(
                    "ledger", group, GuidanceEntry("ledger", ref.resource, chosen.decision.id, relation, text, tokens)
                )
            )
    if missing:
        warnings.append(MISSING_ANSWER_WARNING.format(count=missing))
    if (note := _soft_cap_warning(sizes)) is not None:
        warnings.append(note)
    return candidates, tuple(warnings)


def _soft_cap_warning(sizes: Sequence[int | None]) -> str | None:
    """The one size note when every size is known and they pass the cap; skipped when any is unknown."""
    if any(size is None for size in sizes):
        return None
    total = sum(size for size in sizes if size is not None)
    return LEDGER_SOFT_CAP_WARNING.format(tokens=total, cap=LEDGER_SOFT_CAP) if total > LEDGER_SOFT_CAP else None
