"""Hold resolution through the shared decision-owner module."""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import date
from pathlib import Path

import pytest
from gw_kernel.workspace.init import apply_init, plan_init
from gw_pipeline import decision_owner as owners
from okf_ext.locking import locked
from okf_io import load_bundle
from work_tracker_okf.items import IGNORE, load_items

TODAY = date(2026, 9, 13)
EPIC = "work/epic-a"
CHILD = f"{EPIC}/children/bug-a"
SIBLING = f"{EPIC}/children/bug-b"
LONE = "work/bug-lone"


def _layout(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    return apply_init(plan_init(repo / ".works", today=TODAY, topic="Holds")).layout


def _page(layout, path: str, type: str, phase: str = "execute") -> None:
    page = layout.bundle_dir / f"{path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: {type}\ntitle: {path}\ndescription: d\nstatus: stable\nwork_status: in-progress\n"
        f"owner: pat\nphase: {phase}\neffort: medium\nopened: 2026-08-01\nupdated: 2026-08-01\n"
        "affects:\n- packages/a\n---\n\n## Summary\nd\n",
        encoding="utf-8",
        newline="",
    )


def _ledger(layout, owner: str, text: str) -> None:
    ledger = layout.bundle_dir / f"{owner}/references/00-decisions.md"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(text, encoding="utf-8", newline="")


def test_holds_resolve_through_nearest_and_self_owners(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    _page(layout, LONE, "Bug")
    _ledger(
        layout,
        EPIC,
        f"## D-001 — a\nstatus: answered\naffects: [{CHILD}]\n\n"
        f"## D-002 — b\nstatus: open\naffects: [{CHILD}]\nhold: skip\nphase: execute\n\n"
        f"## D-003 — c\nstatus: open\naffects: [{CHILD}]\n",
    )
    _ledger(layout, LONE, f"## D-001 — d\nstatus: open\naffects: [{LONE}]\n")
    bundle = load_bundle(layout.bundle_dir, ignore=IGNORE)
    items = load_items(bundle)
    child = owners.hold_for(items, bundle.root, CHILD)
    assert child is not None and (child.decision_id, child.shape, child.phase) == ("D-002", "skip", "execute")
    assert owners.hold_for(items, bundle.root, EPIC) is None
    assert owners.hold_for(items, bundle.root, "work/unknown") is None
    by_path = owners.holds_by_path(items, bundle.root)
    assert set(by_path) == {CHILD, LONE}
    assert by_path[LONE].shape == "question"


def test_locked_decision_owner_yields_a_fresh_in_lock_projection(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    with owners.locked_decision_owner(layout, CHILD) as context:
        assert context.owner.owner_path == EPIC
        assert context.owner.redirected_from == CHILD
        assert context.owner.ledger == layout.bundle_dir / f"{EPIC}/references/00-decisions.md"
        assert CHILD in {item.path for item in context.items}
        assert owners.hold_in(context, CHILD) is None
    expected = layout.cache_dir / "decisions" / f"{hashlib.sha256(EPIC.encode()).hexdigest()}.lock"
    assert owners.decision_lock_path(layout, EPIC) == expected


def test_owner_changes_are_retried_at_most_three_times_then_refused(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    seen: list[str] = []

    def in_lock(items, path):
        seen.append(CHILD)
        return CHILD

    # Before the lock the owner reads as the Epic; inside it, as the child.
    monkeypatch.setattr(owners, "decision_owner", in_lock)
    with (
        pytest.raises(ValueError, match=f"decision owner of {CHILD} changed during locking; re-run"),
        owners.locked_decision_owner(layout, CHILD),
    ):
        raise AssertionError("must never yield")
    assert len(seen) == owners.MAX_OWNER_ATTEMPTS == 3


def test_a_single_reparent_settles_within_one_retry(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    candidates = iter([CHILD, EPIC])
    monkeypatch.setattr(owners, "resolve_owner_path", lambda layout, path: next(candidates))
    with owners.locked_decision_owner(layout, CHILD) as context:
        assert context.owner.owner_path == EPIC
    assert next(candidates, None) is None


def test_unknown_paths_are_caller_errors(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    with pytest.raises(ValueError, match="unknown work item"):
        owners.decision_context(layout, "work/nope")


def test_read_ledgers_reads_each_owner_once(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    _page(layout, SIBLING, "Bug")
    _page(layout, LONE, "Bug")
    _ledger(layout, EPIC, f"## D-001 — a\nstatus: bogus\naffects: [{CHILD}]\n")
    bundle = load_bundle(layout.bundle_dir, ignore=IGNORE)
    items = load_items(bundle)
    reads: list[Path] = []
    load = owners._decisions.load

    def counting(ledger: Path):
        reads.append(ledger)
        return load(ledger)

    monkeypatch.setattr(owners._decisions, "load", counting)
    reading = owners.read_ledgers(items, bundle.root)

    assert set(Counter(reads).values()) == {1}
    assert set(reads) == {ledger.path for ledger in reading.ledgers.values()}
    assert dict(reading.owner_of) == {EPIC: EPIC, CHILD: EPIC, SIBLING: EPIC, LONE: LONE}
    epic = reading.for_path(SIBLING)
    assert epic is not None and epic.owner == EPIC
    assert epic.path == bundle.root / f"{EPIC}/references/00-decisions.md"
    assert [decision.id for decision in epic.entries] == ["D-001"]
    assert epic.warnings
    lone = reading.for_path(LONE)
    assert lone is not None and (lone.entries, lone.warnings) == ((), ())
    assert reading.for_path("work/unknown") is None


def test_pure_holds_match_the_bundle_root_forms(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    _page(layout, SIBLING, "Bug")
    _ledger(
        layout,
        EPIC,
        f"## D-001 — a\nstatus: open\naffects: [{CHILD}]\n\n## D-002 — b\nstatus: answered\naffects: [{SIBLING}]\n",
    )
    bundle = load_bundle(layout.bundle_dir, ignore=IGNORE)
    items = load_items(bundle)
    reading = owners.read_ledgers(items, bundle.root)
    paths = [SIBLING, CHILD, CHILD, "work/unknown"]

    by_path = owners.holds_by_path_in(reading)
    assert by_path == owners.holds_by_path(items, bundle.root)
    assert set(by_path) == {CHILD}
    reports = owners.open_holds_in(reading, paths)
    assert reports == owners.open_holds(items, bundle.root, paths)
    assert [(report.path, report.owner_path, report.decision.id) for report in reports] == [(CHILD, EPIC, "D-001")]
    assert reports[0].ledger_path == str(bundle.root / f"{EPIC}/references/00-decisions.md")


FEATURE = f"{EPIC}/children/feature-a"
GRANDCHILD = f"{FEATURE}/children/bug-deep"
SPIKE = f"{EPIC}/children/spike-a"
UNDER_SPIKE = f"{SPIKE}/children/bug-under-spike"
ARCHIVED = "work/_archive/epic-old"
ARCHIVED_CHILD = f"{ARCHIVED}/children/bug-old"
ORPHAN = f"{EPIC}/children/feature-gone/children/bug-orphan"


def _tree(layout) -> None:
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    _page(layout, FEATURE, "Feature")
    _page(layout, GRANDCHILD, "Bug")
    _page(layout, SPIKE, "Spike")
    _page(layout, UNDER_SPIKE, "Bug")
    _page(layout, ARCHIVED, "Epic")
    _page(layout, ARCHIVED_CHILD, "Bug")
    _page(layout, LONE, "Bug")
    _page(layout, ORPHAN, "Bug")


@pytest.mark.parametrize(
    ("path", "owner"),
    [
        (LONE, LONE),
        (EPIC, EPIC),
        (CHILD, EPIC),
        (FEATURE, FEATURE),
        (GRANDCHILD, FEATURE),
        (UNDER_SPIKE, EPIC),
        (ARCHIVED, ARCHIVED),
        (ARCHIVED_CHILD, ARCHIVED),
        (ORPHAN, ORPHAN),
    ],
)
def test_the_owner_resolves_from_the_ancestor_pages_alone(tmp_path: Path, path: str, owner: str) -> None:
    layout = _layout(tmp_path)
    _tree(layout)
    assert owners.resolve_owner_path(layout, path) == owner
    assert owners.decision_context(layout, path).owner.owner_path == owner


@pytest.mark.parametrize("path", ["work/nope", "sources/not-an-item", f"{EPIC}/references/bug-a", "work/EPIC-A"])
def test_the_path_only_resolver_refuses_unknown_items(tmp_path: Path, path: str) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    with pytest.raises(ValueError, match="unknown work item"):
        owners.resolve_owner_path(layout, path)


def test_a_page_that_is_not_utf8_is_an_unknown_item_and_a_broken_link(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, FEATURE, "Feature")
    _page(layout, GRANDCHILD, "Bug")
    (layout.bundle_dir / f"{FEATURE}.md").write_bytes(b"---\ntype: Feature\n---\n\xff\xfe\n")
    with pytest.raises(ValueError, match="unknown work item"):
        owners.resolve_owner_path(layout, FEATURE)
    assert owners.resolve_owner_path(layout, GRANDCHILD) == GRANDCHILD
    assert owners.decision_context(layout, GRANDCHILD).owner.owner_path == GRANDCHILD


def test_a_page_without_a_readable_type_owns_nothing(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, FEATURE, "Feature")
    _page(layout, GRANDCHILD, "Bug")
    (layout.bundle_dir / f"{FEATURE}.md").write_text("---\ntype: [Feature\n---\n", encoding="utf-8", newline="")
    assert owners.resolve_owner_path(layout, GRANDCHILD) == EPIC
    assert owners.decision_context(layout, GRANDCHILD).owner.owner_path == EPIC


def _count_bundle_loads(monkeypatch) -> list[int]:
    loads: list[int] = []
    load = owners.load_workspace_bundle

    def counting(*args, **kwargs):
        loads.append(1)
        return load(*args, **kwargs)

    monkeypatch.setattr(owners, "load_workspace_bundle", counting)
    return loads


def _record_locks(monkeypatch) -> list[Path]:
    taken: list[Path] = []
    lock = owners._locked_file

    def recording(path: Path):
        taken.append(path)
        return lock(path)

    monkeypatch.setattr(owners, "_locked_file", recording)
    return taken


def test_the_owner_only_lock_loads_no_bundle(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    loads = _count_bundle_loads(monkeypatch)
    with owners.locked_owner_path(layout, CHILD) as owner:
        assert owner == EPIC
    assert loads == []


def test_the_context_lock_loads_the_bundle_once(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    loads = _count_bundle_loads(monkeypatch)
    with owners.locked_decision_owner(layout, CHILD) as context:
        assert context.owner.owner_path == EPIC
    assert loads == [1]


def test_both_locks_hold_the_owner_lock_file(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    taken = _record_locks(monkeypatch)
    with (
        owners.locked_owner_path(layout, CHILD),
        pytest.raises(OSError),
        locked(owners.decision_lock_path(layout, EPIC), blocking=False),
    ):
        raise AssertionError("the owner lock must be held")
    with owners.locked_decision_owner(layout, CHILD):
        pass
    assert taken == [owners.decision_lock_path(layout, EPIC)] * 2


def test_the_owner_only_lock_retries_a_reparent_then_refuses(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _page(layout, EPIC, "Epic")
    _page(layout, CHILD, "Bug")
    settled = iter([CHILD, EPIC, EPIC, EPIC])
    monkeypatch.setattr(owners, "resolve_owner_path", lambda layout, path: next(settled))
    with owners.locked_owner_path(layout, CHILD) as owner:
        assert owner == EPIC
    assert next(settled, None) is None

    seen: list[str] = []
    flapping = iter([EPIC, CHILD] * owners.MAX_OWNER_ATTEMPTS)

    def resolve(layout, path):
        seen.append(next(flapping))
        return seen[-1]

    monkeypatch.setattr(owners, "resolve_owner_path", resolve)
    with (
        pytest.raises(ValueError, match=f"decision owner of {CHILD} changed during locking; re-run"),
        owners.locked_owner_path(layout, CHILD),
    ):
        raise AssertionError("must never yield")
    assert len(seen) == 2 * owners.MAX_OWNER_ATTEMPTS == 6


def test_the_owner_only_lock_refuses_an_unknown_item_without_locking(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    taken = _record_locks(monkeypatch)
    with pytest.raises(ValueError, match="unknown work item"), owners.locked_owner_path(layout, "work/nope"):
        raise AssertionError("must never yield")
    assert taken == []
