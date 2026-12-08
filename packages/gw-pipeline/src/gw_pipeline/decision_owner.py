"""Decision ownership for the work verticals: who owns a ledger, which open
decisions hold which items, and (Task 6) the lock filing and advance share.

Layer 0 on purpose. `gw_work` (filing, `gw work next`) and
`gw_orchestrate` (`gw work advance`, the planner) both need it,
and the slice boundary forbids the kernel from importing orchestration.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from gw_kernel.workspace.bundle import load_workspace_bundle
from gw_kernel.workspace.layout import WorkspaceLayout
from okf_ext.locking import locked as _locked_file
from okf_io import Bundle, Document, parse
from work_tracker_okf import decisions as _decisions
from work_tracker_okf.decisions import HoldFact
from work_tracker_okf.hierarchy import decision_owner
from work_tracker_okf.items import IGNORE, WorkItem, load_items
from work_tracker_okf.mutation import DirectoryPrecondition, PlannedWrite, WorkMutationPlan
from work_tracker_okf.paths import item_page, parse_item_path
from work_tracker_okf.snapshot import WorkSnapshot
from work_tracker_okf.sources import upsert
from work_tracker_okf.vocabulary import PARENT_TYPES

#: A real reparent settles within one retry; a third consecutive owner change
#: is concurrent reparenting a human should look at.
MAX_OWNER_ATTEMPTS = 3


@dataclass(frozen=True, slots=True)
class DecisionOwner:
    """The decision owner (nearest Release/Epic/Feature, else the item itself)."""

    owner_path: str
    redirected_from: str | None
    ledger: Path


@dataclass(frozen=True, slots=True)
class DecisionContext:
    """One bundle projection and its decision owner for a command."""

    owner: DecisionOwner
    bundle: Bundle
    items: WorkSnapshot


@dataclass(frozen=True, slots=True)
class HoldReport:
    """One open decision holding a planned item, wherever its ledger lives."""

    path: str
    owner_path: str
    ledger_path: str
    decision: _decisions.Decision


@dataclass(frozen=True, slots=True)
class OwnerLedger:
    """One decision owner's ledger as read; an absent file reads as empty."""

    owner: str
    path: Path
    entries: tuple[_decisions.Decision, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LedgerReading:
    """Every decision ledger of a set of items, each read once."""

    #: Item path to owner path, for every item that has an owner.
    owner_of: Mapping[str, str]
    #: Owner path to its ledger.
    ledgers: Mapping[str, OwnerLedger]

    def for_path(self, path: str) -> OwnerLedger | None:
        """The ledger of *path*'s decision owner; `None` for a path not read."""
        owner = self.owner_of.get(path)
        return None if owner is None else self.ledgers[owner]


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def planned_write(
    member: str,
    before: bytes | None,
    after: bytes,
    *,
    source_member: str | None = None,
) -> PlannedWrite:
    """Retain the planner's preimage instead of resnapshotting live state."""
    return PlannedWrite(member, _digest(before) if before is not None else None, after, source_member)


def write_plan(
    root: Path,
    operation: Literal["file", "indexes"],
    writes: Sequence[PlannedWrite],
    *,
    mkdirs: Sequence[str] = (),
    validate_paths: Sequence[str] = (),
    warnings: Sequence[str] = (),
    directory_preconditions: Sequence[DirectoryPrecondition] = (),
) -> WorkMutationPlan:
    planned = tuple(sorted(writes, key=lambda write: write.member))
    directories = tuple(
        sorted(set(mkdirs) | {Path(write.member).parent.as_posix() for write in planned if "/" in write.member})
    )
    return WorkMutationPlan(
        root=root,
        operation=operation,
        path_mapping=MappingProxyType({}),
        move_plan=None,
        moves=(),
        writes=planned,
        deletes=(),
        mkdirs=directories,
        warnings=tuple(warnings),
        refusals=(),
        validate_paths=tuple(sorted(set(validate_paths))),
        directory_preconditions=tuple(sorted(directory_preconditions, key=lambda condition: condition.member)),
    )


def decision_mutation(
    context: DecisionContext,
    plan: _decisions.DecisionPlan,
    ledger_before: bytes | None,
    extra_writes: Sequence[PlannedWrite] = (),
    *,
    page_edits: Mapping[str, Callable[[Document], None]] = MappingProxyType({}),
    validate_paths: Sequence[str] = (),
    directory_preconditions: Sequence[DirectoryPrecondition] = (),
) -> WorkMutationPlan:
    """The ledger write, the owner page's ledger link and any further page edits as one plan.

    The owner page gets the ledger `upsert`, then its `page_edits` entry; every
    other `page_edits` key is read from the bundle, edited and written. Writes
    whose bytes are unchanged are dropped.
    """
    owner_path = context.owner.owner_path
    root = context.bundle.root
    ledger_member = context.owner.ledger.relative_to(root).as_posix()
    ledger_text = _decisions.render(_decisions.parse(plan.snapshot.text).preamble, plan.after)
    candidates: list[tuple[str, bytes | None, bytes]] = [(ledger_member, ledger_before, ledger_text.encode("utf-8"))]
    for member_path in dict.fromkeys((owner_path, *page_edits)):
        page = item_page(member_path)
        before = (
            page.path(root).read_bytes()
            if member_path == owner_path
            else context.bundle.concepts[member_path].serialize().encode("utf-8")
        )
        document = parse(before.decode("utf-8"), path=page.path(root))
        if member_path == owner_path:
            upsert(document, _decisions.ledger_ref(owner_path), title="Decisions")
        edit = page_edits.get(member_path)
        if edit is not None:
            edit(document)
        candidates.append((page.rel, before, document.serialize().encode("utf-8")))
    writes = tuple(
        planned_write(member, before, after) for member, before, after in candidates if before != after
    ) + tuple(extra_writes)
    return write_plan(
        root,
        "file",
        writes,
        validate_paths=validate_paths or (owner_path,),
        warnings=plan.warnings,
        directory_preconditions=directory_preconditions,
    )


def decision_lock_path(layout: WorkspaceLayout, owner_path: str) -> Path:
    digest = hashlib.sha256(owner_path.encode("utf-8")).hexdigest()
    return layout.cache_dir / "decisions" / f"{digest}.lock"


def decision_context(layout: WorkspaceLayout, path: str) -> DecisionContext:
    bundle = load_workspace_bundle(layout, ignore=IGNORE)
    items = load_items(bundle)
    if path not in items.by_path:
        raise ValueError(f"unknown work item {path!r}")
    owner_path = decision_owner(items, path)
    if owner_path is None:  # pragma: no cover -- a known path always has an owner (D-001)
        raise ValueError(f"unknown work item {path!r}")
    ledger = _decisions.ledger_ref(owner_path).path(bundle.root)
    return DecisionContext(DecisionOwner(owner_path, None if path == owner_path else path, ledger), bundle, items)


def _page_type(root: Path, path: str) -> str | None:
    """The `type` of *path*'s page; `None` when the bundle would not hold it as a concept.

    Every segment must be spelled as the directory lists it, so a
    case-insensitive filesystem cannot admit a path the bundle's
    case-sensitive index would not.
    """
    current = root
    for segment in item_page(path).rel.split("/"):
        try:
            if all(entry.name != segment for entry in current.iterdir()):
                return None
        except OSError:
            return None
        current /= segment
    try:
        text = current.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    kind = parse(text, path=current).fm_data(dates="iso").get("type")
    return kind if isinstance(kind, str) else ""


def resolve_owner_path(layout: WorkspaceLayout, path: str) -> str:
    """`decision_context(layout, path).owner.owner_path`, read from *path*'s own chain alone.

    The owner depends only on the path grammar and the `type` of the item's
    page and its ancestors' pages, so this reads at most one page per level
    instead of the bundle. A missing or unreadable ancestor ends the walk the
    way `nearest_parent` does: the item then owns its own ledger.
    """
    location = parse_item_path(path)
    if location is None:
        raise ValueError(f"unknown work item {path!r}")
    for current in (path, *reversed(location.ancestor_paths)):
        kind = _page_type(layout.bundle_dir, current)
        if kind is None:
            if current == path:
                raise ValueError(f"unknown work item {path!r}")
            return path
        if kind in PARENT_TYPES:
            return current
    return path


@contextmanager
def locked_owner_path(layout: WorkspaceLayout, path: str) -> Iterator[str]:
    """Take *path*'s decision-owner lock and yield the owner path, loading no bundle.

    The same lock file and retry bound as `locked_decision_owner`, for a
    caller that needs the exclusion but not the projection.
    """
    for _attempt in range(MAX_OWNER_ATTEMPTS):
        candidate = resolve_owner_path(layout, path)
        with _locked_file(decision_lock_path(layout, candidate)):
            if resolve_owner_path(layout, path) != candidate:
                continue
            yield candidate
            return
    raise ValueError(f"decision owner of {path} changed during locking; re-run")


@contextmanager
def locked_decision_owner(layout: WorkspaceLayout, path: str) -> Iterator[DecisionContext]:
    """Take *path*'s decision-owner lock and yield a projection read inside it.

    The one lock hold filing and stage advance share, before bundle/executor
    locks. Return/dispatch admission and dispatch-key ownership, where used,
    are acquired outside this lock. A caller applies its writes before leaving
    the block. The lock to take is resolved from the item's own chain
    (`resolve_owner_path`); the bundle is loaded once, under the lock, and its
    owner is compared to that candidate. A change (a reparent) retries, at most
    `MAX_OWNER_ATTEMPTS` times, and nothing is written when the bound is hit.
    """
    for _attempt in range(MAX_OWNER_ATTEMPTS):
        candidate = resolve_owner_path(layout, path)
        with _locked_file(decision_lock_path(layout, candidate)):
            current = decision_context(layout, path)
            if current.owner.owner_path != candidate:
                continue
            yield current
            return
    raise ValueError(f"decision owner of {path} changed during locking; re-run")


def hold_in(context: DecisionContext, path: str) -> HoldFact | None:
    held = _decisions.holds_for(_decisions.load(context.owner.ledger).entries, path)
    return _decisions.hold_fact(held[0], path) if held else None


def hold_for(items: Sequence[WorkItem], bundle_root: Path, path: str) -> HoldFact | None:
    """The lowest-numbered open decision naming *path* in its owner's ledger."""
    owner = decision_owner(items, path)
    if owner is None:
        return None
    held = _decisions.holds_for(_decisions.load(_decisions.ledger_ref(owner).path(bundle_root)).entries, path)
    return _decisions.hold_fact(held[0], path) if held else None


def read_ledgers(items: Sequence[WorkItem], bundle_root: Path) -> LedgerReading:
    """Read the ledger of every item's decision owner, once per distinct owner."""
    owner_of: dict[str, str] = {}
    ledgers: dict[str, OwnerLedger] = {}
    for item in items:
        owner = decision_owner(items, item.path)
        if owner is None:  # pragma: no cover -- `item` came out of `items`
            continue
        owner_of[item.path] = owner
        if owner not in ledgers:
            path = _decisions.ledger_ref(owner).path(bundle_root)
            parsed = _decisions.load(path)
            ledgers[owner] = OwnerLedger(owner, path, tuple(parsed.entries), tuple(parsed.warnings))
    return LedgerReading(MappingProxyType(owner_of), MappingProxyType(ledgers))


def holds_by_path_in(reading: LedgerReading) -> dict[str, HoldFact]:
    """Every held item's lowest open hold."""
    found: dict[str, HoldFact] = {}
    for path, owner in reading.owner_of.items():
        held = _decisions.holds_for(reading.ledgers[owner].entries, path)
        if held:
            found[path] = _decisions.hold_fact(held[0], path)
    return found


def open_holds_in(reading: LedgerReading, paths: Collection[str]) -> tuple[HoldReport, ...]:
    """Every open hold on *paths*, sorted by path and decision number."""
    reports: list[HoldReport] = []
    for path in sorted(set(paths)):
        ledger = reading.for_path(path)
        if ledger is None:
            continue
        reports.extend(
            HoldReport(path, ledger.owner, str(ledger.path), decision)
            for decision in _decisions.holds_for(ledger.entries, path)
        )
    return tuple(reports)


def holds_by_path(items: Sequence[WorkItem], bundle_root: Path) -> dict[str, HoldFact]:
    """`holds_by_path_in` over a fresh reading of *items*' ledgers."""
    return holds_by_path_in(read_ledgers(items, bundle_root))


def open_holds(items: Sequence[WorkItem], bundle_root: Path, paths: Collection[str]) -> tuple[HoldReport, ...]:
    """`open_holds_in` over a fresh reading of *items*' ledgers."""
    return open_holds_in(read_ledgers(items, bundle_root), paths)


__all__ = [
    "MAX_OWNER_ATTEMPTS",
    "DecisionContext",
    "DecisionOwner",
    "HoldReport",
    "LedgerReading",
    "OwnerLedger",
    "decision_context",
    "decision_lock_path",
    "decision_mutation",
    "hold_for",
    "hold_in",
    "holds_by_path",
    "holds_by_path_in",
    "locked_decision_owner",
    "locked_owner_path",
    "open_holds",
    "open_holds_in",
    "planned_write",
    "read_ledgers",
    "resolve_owner_path",
    "write_plan",
]
