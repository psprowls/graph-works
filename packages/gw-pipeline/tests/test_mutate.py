"""The mutation owner: one retry policy over both ways of proposing a mutation.

Planning, snapshotting and writes are real throughout; only the race is
injected, and the wait is recorded instead of slept.
"""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from gw_kernel.testing.transactions import plan as make_plan
from gw_kernel.testing.transactions import workspace
from gw_kernel.workspace.commits import WorkspaceCommit
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.repos import resolve_repos
from gw_pipeline import mutate as owner
from gw_pipeline import transactions
from gw_pipeline.mutate import Mutated, Planned, Proposal, Round, apply_proposal, lost_race, mutate
from gw_pipeline.transactions import (
    LOCK_TIMEOUT_FAILURE,
    MutationApplication,
    held_bundle_lock,
    only_stale_inventory,
)
from okf_io import load_bundle
from work_tracker_okf.indexes import reconcile_entries, render_entry
from work_tracker_okf.items import load_items
from work_tracker_okf.mutation import MutationRefusal, PlannedWrite, WorkMutationPlan
from work_tracker_okf.retry import LostRacePolicy

_PAGE = (
    "---\ntype: Bug\ntitle: X\ndescription: D\nstatus: stable\nwork_status: open\nphase: {phase}\n"
    "effort: medium\nopened: 2026-08-01\nupdated: 2026-08-01\n---\n\n## Summary\nD\n"
)


def _policy(sleeps: list[float]) -> LostRacePolicy:
    return LostRacePolicy(sleep=sleeps.append)


def _seeded(tmp_path: Path) -> WorkspaceLayout:
    layout = workspace(tmp_path)
    (layout.bundle_dir / "log.md").write_bytes(b"# Log\n")
    return layout


def _log_plan(layout: WorkspaceLayout) -> WorkMutationPlan:
    """Append to `log.md` against its current bytes, and create `new.md`."""
    before = (layout.bundle_dir / "log.md").read_bytes()
    return make_plan(
        layout,
        writes=(
            PlannedWrite("log.md", hashlib.sha256(before).hexdigest(), before + b"\nentry\n"),
            PlannedWrite("new.md", None, b"authored\n"),
        ),
    )


def _race_log(monkeypatch: pytest.MonkeyPatch, layout: WorkspaceLayout, *, times: int) -> None:
    """Append to `log.md` just after the snapshot copies it, *times* times."""
    real = transactions._copy_live_entry
    remaining = [times]

    def raced(root, member, destination, **kwargs):
        real(root, member, destination, **kwargs)
        if member == "log.md" and remaining[0]:
            remaining[0] -= 1
            with (layout.bundle_dir / member).open("ab") as stream:
                stream.write(b"\nforeign append\n")

    monkeypatch.setattr(transactions, "_copy_live_entry", raced)


def _spy(monkeypatch: pytest.MonkeyPatch, *, before=None) -> list[tuple[WorkMutationPlan, dict]]:
    """Record every engine call through the owner's own import."""
    real = owner.apply_mutation
    calls: list[tuple[WorkMutationPlan, dict]] = []

    def observed(layout, plan, **kwargs):
        calls.append((plan, kwargs))
        if before is not None:
            before(len(calls))
        return real(layout, plan, **kwargs)

    monkeypatch.setattr(owner, "apply_mutation", observed)
    return calls


def _index_workspace(tmp_path: Path) -> WorkspaceLayout:
    layout = workspace(tmp_path)
    page = layout.bundle_dir / "work/bug-x.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_PAGE.format(phase="design"), encoding="utf-8", newline="")
    (layout.bundle_dir / "work/index.md").write_bytes(b"# Work\n")
    return layout


def _set_phase(layout: WorkspaceLayout, phase: str) -> None:
    (layout.bundle_dir / "work/bug-x.md").write_text(_PAGE.format(phase=phase), encoding="utf-8", newline="")


def _index_plan(layout: WorkspaceLayout) -> WorkMutationPlan:
    """An `indexes` plan rendered from the items as they stand now."""
    before = (layout.bundle_dir / "work/index.md").read_bytes()
    items = load_items(load_bundle(layout.bundle_dir))
    after = reconcile_entries(before.decode("utf-8"), tuple(render_entry(item) for item in items))
    write = PlannedWrite("work/index.md", hashlib.sha256(before).hexdigest(), after.encode("utf-8"))
    return replace(make_plan(layout, writes=(write,)), operation="indexes")


def test_mutate_replans_on_snapshot_instability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _seeded(tmp_path)
    _race_log(monkeypatch, layout, times=1)
    sleeps: list[float] = []
    rounds: list[Round] = []
    plans: list[WorkMutationPlan] = []

    def planner(current: Round) -> Planned[int]:
        rounds.append(current)
        plans.append(_log_plan(layout))
        return Planned(current.attempt, Proposal(plans[-1], commit=None))

    result = mutate(layout, planner, apply=True, policy=_policy(sleeps))

    assert [r.attempt for r in rounds] == [0, 1]
    digests = [next(w.before_digest for w in p.writes if w.member == "log.md") for p in plans]
    assert digests[0] != digests[1]
    assert result.application is not None and result.application.ok, result.application
    assert (result.result, result.attempts) == (1, 2)
    assert sleeps == [0.05]


def test_apply_proposal_reapplies_same_plan_on_snapshot_instability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _seeded(tmp_path)
    # The race must leave the plan's preimage true: the foreign write is
    # undone before the second attempt, so the fixed plan still applies.
    pristine = (layout.bundle_dir / "log.md").read_bytes()
    _race_log(monkeypatch, layout, times=1)

    def restore(attempt: int) -> None:
        if attempt == 2:
            (layout.bundle_dir / "log.md").write_bytes(pristine)

    calls = _spy(monkeypatch, before=restore)
    sleeps: list[float] = []
    plan = _log_plan(layout)

    application = apply_proposal(layout, Proposal(plan, commit=None), policy=_policy(sleeps))

    assert len(calls) == 2
    assert calls[0][0] is plan and calls[1][0] is plan
    assert application.ok, application.failures
    assert sleeps == [0.05]


def test_mutate_retries_stale_inventory_and_apply_proposal_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def sibling_advances_once(attempt: int) -> None:
        if attempt == 1:
            _set_phase(layout, "plan")

    sleeps: list[float] = []
    layout = _index_workspace(tmp_path / "replanned")
    with monkeypatch.context() as patch:
        _spy(patch, before=sibling_advances_once)
        result = mutate(
            layout,
            lambda _: Planned(None, Proposal(_index_plan(layout), commit=None)),
            apply=True,
            policy=_policy(sleeps),
        )
    assert result.application is not None and result.application.ok, result.application
    assert result.attempts == 2
    assert sleeps == [0.05]

    sleeps.clear()
    layout = _index_workspace(tmp_path / "fixed")
    calls = _spy(monkeypatch, before=sibling_advances_once)
    application = apply_proposal(layout, Proposal(_index_plan(layout), commit=None), policy=_policy(sleeps))

    assert len(calls) == 1
    assert only_stale_inventory(application), application
    assert sleeps == []


def test_cap_returns_last_application_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _seeded(tmp_path)
    _race_log(monkeypatch, layout, times=3)
    real = owner.apply_mutation
    returned: list[MutationApplication] = []

    def observed(*args, **kwargs):
        returned.append(real(*args, **kwargs))
        return returned[-1]

    monkeypatch.setattr(owner, "apply_mutation", observed)
    sleeps: list[float] = []

    result = mutate(
        layout, lambda _: Planned(None, Proposal(_log_plan(layout), commit=None)), apply=True, policy=_policy(sleeps)
    )

    assert result.attempts == 3
    assert result.application is returned[-1]
    assert result.application.snapshot_retryable
    assert sleeps == [0.05, 0.1]
    assert not (layout.bundle_dir / "new.md").exists()


@pytest.mark.parametrize("cause", ["refusal", "postcondition", "rollback"])
def test_non_lost_race_outcomes_return_after_one_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    layout = _index_workspace(tmp_path)
    write = PlannedWrite("new.md", None, b"authored\n")
    if cause == "refusal":
        plan = replace(make_plan(layout, writes=(write,)), refusals=(MutationRefusal("new.md", "no", "refused"),))
    elif cause == "postcondition":
        plan = replace(make_plan(layout, writes=(write,)), validate_paths=("work/bug-missing",))
    else:
        # Stale inventory, which `mutate` would replan -- but the rollback fails.
        plan = _index_plan(layout)
        _set_phase(layout, "plan")

        def broken(*args, **kwargs):
            raise OSError("restore refused")

        monkeypatch.setattr(transactions, "_restore_snapshot", broken)
    calls = _spy(monkeypatch)
    sleeps: list[float] = []

    result = mutate(layout, lambda _: Planned(None, Proposal(plan, commit=None)), apply=True, policy=_policy(sleeps))

    assert result.application is not None and not result.application.ok
    if cause == "rollback":
        assert any(failure.startswith("rollback") for failure in result.application.failures)
    assert (len(calls), result.attempts, sleeps) == (1, 1, [])


def test_lock_timeout_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _seeded(tmp_path)
    calls = _spy(monkeypatch)
    sleeps: list[float] = []
    proposal = Proposal(_log_plan(layout), commit=None, lock_timeout=0.01)

    # The lock is re-entrant for its holder, so the contender is another thread.
    with held_bundle_lock(layout), ThreadPoolExecutor(max_workers=1) as pool:
        application = pool.submit(apply_proposal, layout, proposal, policy=_policy(sleeps)).result(10)

    assert application.failures == (LOCK_TIMEOUT_FAILURE,)
    assert (len(calls), sleeps) == (1, [])


def test_dry_run_plans_once_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _seeded(tmp_path)
    calls = _spy(monkeypatch)
    rounds: list[Round] = []

    def planner(current: Round) -> Planned[str]:
        rounds.append(current)
        return Planned("planned", Proposal(_log_plan(layout), commit=None))

    result = mutate(layout, planner, apply=False)

    assert result == Mutated("planned", None, 1)
    assert (len(rounds), calls) == (1, [])
    assert not (layout.bundle_dir / "new.md").exists()
    assert (layout.bundle_dir / "log.md").read_bytes() == b"# Log\n"


def test_none_proposal_returns_without_applying(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _seeded(tmp_path)
    calls = _spy(monkeypatch)

    result = mutate(layout, lambda _: Planned("nothing to do", None), apply=True)

    assert result == Mutated("nothing to do", None, 1)
    assert calls == []


def test_planner_that_skips_round_bundle_loads_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _seeded(tmp_path)
    loads: list[object] = []
    real = owner.load_workspace_bundle

    def counted(*args, **kwargs):
        loads.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, "load_workspace_bundle", counted)
    calls = _spy(monkeypatch)

    result = mutate(layout, lambda _: Planned(None, Proposal(_log_plan(layout), commit=None)), apply=True)

    assert result.application is not None and result.application.ok
    assert loads == []
    assert calls[0][1]["baseline_bundle"] is None


def test_plumbing_defaults_reach_the_engine(
    code_layout: WorkspaceLayout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = code_layout
    plan = make_plan(layout)
    seen: list[tuple[WorkspaceLayout, WorkMutationPlan, dict]] = []
    stub = MutationApplication("t", tmp_path / "journal", (), (), (), (), (), False)

    def engine(target, planned, **kwargs):
        seen.append((target, planned, kwargs))
        return stub

    monkeypatch.setattr(owner, "apply_mutation", engine)
    bundles = []

    def reads_bundle(current: Round) -> Planned[None]:
        bundles.append(current.bundle)
        assert current.bundle is bundles[-1]
        return Planned(None, Proposal(plan, commit=None))

    mutate(layout, reads_bundle, apply=True)
    target, planned, kwargs = seen[-1]
    assert (target, planned) == (layout, plan)
    assert resolve_repos(layout)
    assert kwargs == {
        "commit": None,
        "lock_timeout": None,
        "repo_root": None,
        "repo_roots": resolve_repos(layout),
        "baseline_bundle": bundles[-1],
        "parse_reuse": None,
        "allowed_new_findings": (),
        "validate_read_set": None,
    }
    assert kwargs["baseline_bundle"] is bundles[-1]

    explicit = load_bundle(layout.bundle_dir)
    commit = WorkspaceCommit("workspace: plumbing")
    reuse: dict = {}

    def validate_read_set() -> None:
        pass

    proposal = Proposal(
        plan,
        commit=commit,
        baseline=explicit,
        repo_root=tmp_path / "root",
        repo_roots=(),
        validate_read_set=validate_read_set,
        parse_reuse=reuse,
        allowed_new_findings=(("a.md", "code"),),
        lock_timeout=1.5,
    )

    def overrides(current: Round) -> Planned[None]:
        assert current.bundle is not explicit
        return Planned(None, proposal)

    mutate(layout, overrides, apply=True)
    apply_proposal(layout, proposal)

    for _, _, kwargs in seen[-2:]:
        assert kwargs["baseline_bundle"] is explicit
        assert kwargs["commit"] is commit
        assert kwargs["parse_reuse"] is reuse
        assert kwargs["validate_read_set"] is validate_read_set
        assert kwargs["repo_root"] == tmp_path / "root"
        assert kwargs["repo_roots"] == ()
        assert kwargs["allowed_new_findings"] == (("a.md", "code"),)
        assert kwargs["lock_timeout"] == 1.5


@pytest.mark.parametrize("replannable", [True, False])
def test_lost_race_replans_stale_inventory_only_when_replannable(tmp_path: Path, replannable: bool) -> None:
    clean = MutationApplication("t", tmp_path / "journal", (), (), (), (), (), False)
    stale = replace(clean, rolled_back=True, failures=(f"validation failed: x: {transactions.STALE_INVENTORY_DETAIL}",))

    assert lost_race(replace(clean, snapshot_retryable=True), replannable=replannable)
    assert lost_race(stale, replannable=replannable) is replannable
    assert not lost_race(clean, replannable=replannable)
