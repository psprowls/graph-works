"""Finish admission claims the worktree a finish merges into, not only its source."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from gw_kernel.workspace.dispatch import parse_rules
from gw_kernel.workspace.repos import ItemRepo
from gw_orchestrate import commands as orchestrate
from gw_pipeline.finish import FinishOccupancy, FinishPlan, FinishTarget
from gw_pipeline.placement import branch_name
from test_orchestrate_plan import _branch_tail_rules, _item, _plan
from work_tracker_okf.decisions import HoldFact

ROOT = "work/epic-x"
A, B = f"{ROOT}/children/feature-a", f"{ROOT}/children/feature-b"
REPO = ItemRepo("code", Path("/repo"), "frontmatter")
RELAY = _branch_tail_rules()
_ATTEND = [{"match": {"stage": "finish"}, "mode": "attend", "prompt_tail": None}]


def _items(b_affects=("packages/b",)):
    return (
        _item(ROOT, type="Epic", phase="execute", child_paths=(A, B), worktree="/epic", branch="epic/x"),
        _item(
            A, phase="finish", work_status="in-progress", affects=("packages/a",), worktree="/wt/a", branch="feature/a"
        ),
        _item(B, phase="finish", work_status="in-progress", affects=b_affects, worktree="/wt/b", branch="feature/b"),
    )


def _target(source: str, branch: str, into: str | None = "/epic") -> FinishTarget:
    return FinishTarget(REPO, source, branch, "epic/x", into)


def _run(finish_plans, *, items=None, **kw):
    return _plan(
        items if items is not None else _items(),
        ROOT,
        dispatch_rules=RELAY,
        finish_plans=finish_plans,
        **kw,
    )


def test_first_accepted_finish_reserves_the_target_in_one_pass() -> None:
    plans = {
        A: FinishPlan((_target("/wt/a", "feature/a"),), ()),
        B: FinishPlan((_target("/wt/b", "feature/b"),), ()),
    }
    result = _run(plans)
    assert [d.slug for d in result.dispatches] == [A]
    assert [(b.path, b.kind) for b in result.blocked] == [(B, "worktree-pending")]


def test_live_finish_blocks_only_the_candidate_on_the_same_target() -> None:
    plans = {
        A: FinishPlan((_target("/wt/a", "feature/a"),), ()),
        B: FinishPlan((_target("/wt/b", "feature/b"),), ()),
    }
    result = _run(plans, live=(orchestrate.session_name(A, "Feature", "finish"),))
    assert result.dispatches == ()
    assert [(b.path, b.kind) for b in result.blocked] == [(B, "worktree-pending")]
    assert f"/epic held by {A}" in result.blocked[0].reason
    assert result.blocked[0].reason.count(f"/epic held by {A}") == 1


@pytest.mark.parametrize("current_phase", ["finish", "execute", "done"])
def test_a_live_finish_keeps_its_target_after_revalidation_fails(current_phase) -> None:
    plans = {
        # Failed admission keeps the occupancy computed placement observed before it failed.
        A: FinishPlan((), ("enclosing anchor dirty",), FinishOccupancy(("/epic",), True)),
        B: FinishPlan((_target("/wt/b", "feature/b"),), ()),
    }
    items = _items()
    items = (
        items[0],
        replace(items[1], phase=current_phase, work_status="resolved" if current_phase == "done" else "in-progress"),
        items[2],
    )
    result = _run(plans, items=items, live=(orchestrate.session_name(A, "Feature", "finish"),))
    assert [(b.path, b.kind) for b in result.blocked] == [(B, "worktree-pending")]


def test_a_live_finish_keeps_failed_target_when_another_repo_still_validates() -> None:
    items = _items()
    items = (items[0], *items[1:])
    ui = ItemRepo("ui", Path("/ui"), "frontmatter")
    plans = {
        A: FinishPlan(
            (FinishTarget(ui, "/ui/a", "feature/a", "epic/x", "/ui/epic"),),
            ("core anchor dirty",),
            FinishOccupancy(("/epic", "/ui/epic"), True),
        ),
        B: FinishPlan((_target("/wt/b", "feature/b"),), ()),
    }
    result = _run(plans, items=items, live=(orchestrate.session_name(A, "Feature", "finish"),))
    assert result.dispatches == ()
    assert [(b.path, b.kind) for b in result.blocked] == [(B, "worktree-pending")]
    assert f"/epic held by {A}" in result.blocked[0].reason


def test_a_refused_first_candidate_does_not_starve_the_second() -> None:
    plans = {
        A: FinishPlan((), ("unverified target",)),
        B: FinishPlan((_target("/wt/b", "feature/b"),), ()),
    }
    result = _run(plans, max_parallel=1)
    assert [d.slug for d in result.dispatches] == [B]
    assert [(b.path, b.kind) for b in result.blocked] == [(A, "worktree-unprovable")]


def test_a_profile_refused_first_candidate_does_not_starve_the_second() -> None:
    plans = {
        A: FinishPlan((_target("/wt/a", "feature/a"),), ()),
        B: FinishPlan((_target("/wt/b", "feature/b"),), ()),
    }
    result = _plan(
        _items(),
        ROOT,
        dispatch_rules=(),
        finish_plans=plans,
    )
    assert {(b.path, b.kind) for b in result.blocked} == {(A, "relay-untailed"), (B, "relay-untailed")}


def test_different_target_worktrees_stay_independent() -> None:
    plans = {
        A: FinishPlan((_target("/wt/a", "feature/a"),), ()),
        B: FinishPlan((_target("/wt/b", "feature/b", into="/other"),), ()),
    }
    result = _run(plans, live=(orchestrate.session_name(A, "Feature", "finish"),))
    assert [d.slug for d in result.dispatches] == [B]


def test_multi_target_finish_blocks_when_any_target_is_held() -> None:
    ui = ItemRepo("ui", Path("/ui"), "frontmatter")
    plans = {
        A: FinishPlan((FinishTarget(ui, "/ui/a", "feature/a", "epic/x", "/ui/epic"),), ()),
        B: FinishPlan(
            (
                _target("/wt/b", "feature/b", into="/epic2"),
                FinishTarget(ui, "/ui/b", "feature/b", "epic/x", "/ui/epic"),
            ),
            (),
        ),
    }
    result = _run(plans, live=(orchestrate.session_name(A, "Feature", "finish"),))
    assert [(b.path, b.kind) for b in result.blocked] == [(B, "worktree-pending")]
    assert "/ui/epic held by" in result.blocked[0].reason


def test_foreign_only_finish_claims_its_foreign_target() -> None:
    ui = ItemRepo("ui", Path("/ui"), "frontmatter")
    plans = {
        A: FinishPlan((FinishTarget(ui, "/ui/a", "feature/a", "epic/x", "/ui/epic"),), ()),
        B: FinishPlan((FinishTarget(ui, "/ui/b", "feature/b", "epic/x", "/ui/epic"),), ()),
    }
    result = _run(plans)
    assert [d.slug for d in result.dispatches] == [A]
    assert [(b.path, b.kind) for b in result.blocked] == [(B, "worktree-pending")]


def test_missing_live_target_checkout_evidence_refuses_mutable_admission() -> None:
    plans = {
        A: FinishPlan((_target("/wt/a", "feature/a", into=None),), ()),
        B: FinishPlan((_target("/wt/b", "feature/b", into="/other"),), ()),
    }
    result = _run(plans, live=(orchestrate.session_name(A, "Feature", "finish"),))
    assert result.dispatches == ()
    assert [(b.path, b.kind) for b in result.blocked] == [(B, "worktree-unprovable")]
    assert A in result.blocked[0].reason


KEY_A = orchestrate.session_name(A, "Feature", "finish")
KEY_B = orchestrate.session_name(B, "Feature", "finish")


def _sibling_plans() -> dict[str, FinishPlan]:
    return {
        A: FinishPlan((_target("/wt/a", "feature/a"),), ()),
        B: FinishPlan((_target("/wt/b", "feature/b"),), ()),
    }


def test_a_live_finish_reports_auto_merge_while_its_sibling_waits_for_the_target() -> None:
    plans = _sibling_plans()
    result = _run(plans, live=(KEY_B,))
    expected = orchestrate.LiveFinish(KEY_B, B, branch_name(ROOT, "Epic"), True, plans[B].targets)
    assert result.live_finishes == (expected,)
    assert [(b.path, b.kind) for b in result.blocked] == [(A, "worktree-pending")]


def test_live_finishes_follow_live_order() -> None:
    result = _run(_sibling_plans(), live=(KEY_B, KEY_A))
    assert [(f.key, f.auto_merge) for f in result.live_finishes] == [(KEY_B, True), (KEY_A, True)]


@pytest.mark.parametrize("max_parallel", [0, 1])
def test_admission_gates_do_not_change_a_live_verdict(max_parallel) -> None:
    items = _items(b_affects=("packages/a",))
    items = (items[0], replace(items[1], phase="execute"), items[2])
    plans = {
        # Incomplete occupancy on the asker itself makes it an uncertain finish owner.
        B: FinishPlan((_target("/wt/b", "feature/b", into=None),), ()),
    }
    result = _run(plans, items=items, live=(KEY_B,), max_parallel=max_parallel)
    assert [(f.path, f.auto_merge) for f in result.live_finishes] == [(B, True)]


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"supervise_merges": True}, id="supervise-merges"),
        pytest.param({"holds": {B: HoldFact(B, "D-001", "question", None)}}, id="open-hold"),
        pytest.param({"finish_plans": {B: FinishPlan((), ("anchor dirty",))}}, id="finish-plan-blockers"),
        pytest.param({"finish_plans": {}}, id="no-finish-plan"),
        pytest.param({"repo_refusals": {B: orchestrate.BlockedItem(B, "invalid", "no repo")}}, id="repo-refusal"),
        pytest.param({"item_repos": {}}, id="no-repo-evidence"),
        pytest.param({"dispatch_rules": ()}, id="unresolvable-profile"),
        pytest.param({"dispatch_rules": "attend"}, id="non-relay-mode"),
    ],
)
def test_a_condition_about_the_item_itself_keeps_a_live_verdict_false(overrides) -> None:
    if overrides.get("dispatch_rules") == "attend":
        overrides = {"dispatch_rules": parse_rules(_ATTEND, source="/ws/dispatch.yaml", attributes={"stage"})}
    kwargs = {"dispatch_rules": RELAY, "finish_plans": _sibling_plans(), "live": (KEY_B,), **overrides}
    result = _plan(_items(), ROOT, **kwargs)
    assert [(f.path, f.auto_merge) for f in result.live_finishes] == [(B, False)]


def test_the_roots_own_live_finish_is_not_auto_merged() -> None:
    items = (_item(ROOT, type="Epic", phase="finish", work_status="in-progress"),)
    key = orchestrate.session_name(ROOT, "Epic", "finish")
    plans = {ROOT: FinishPlan((_target("/epic", "epic/x", into="/main"),), ())}
    result = _run(plans, items=items, live=(key,))
    assert [(f.path, f.auto_merge) for f in result.live_finishes] == [(ROOT, False)]


def test_a_live_finish_outside_the_subtree_is_listed_but_not_auto_merged() -> None:
    items = (*_items(), _item("work/feature-outside", phase="finish", work_status="in-progress"))
    key = orchestrate.session_name("work/feature-outside", "Feature", "finish")
    plans = {"work/feature-outside": FinishPlan((_target("/wt/o", "feature/o", into="/main"),), ())}
    result = _run(plans, items=items, live=(key,))
    assert [(f.path, f.auto_merge) for f in result.live_finishes] == [("work/feature-outside", False)]


@pytest.mark.parametrize("current_phase", ["execute", "done"])
def test_a_live_finish_whose_item_left_finish_is_not_auto_merged(current_phase) -> None:
    items = _items()
    status = "resolved" if current_phase == "done" else "in-progress"
    items = (items[0], items[1], replace(items[2], phase=current_phase, work_status=status))
    result = _run(_sibling_plans(), items=items, live=(KEY_B,))
    assert [(f.path, f.auto_merge) for f in result.live_finishes] == [(B, False)]


@pytest.mark.parametrize("phase", ["design", "plan", "execute"])
def test_a_live_non_finish_key_has_no_live_finish_entry(phase) -> None:
    result = _run(_sibling_plans(), live=(orchestrate.session_name(B, "Feature", phase),))
    assert result.live_finishes == ()


def test_a_terminal_root_reports_no_live_finishes() -> None:
    items = _items()
    items = (replace(items[0], phase="done", work_status="resolved"), *items[1:])
    assert _run(_sibling_plans(), items=items, live=(KEY_B,)).live_finishes == ()


@pytest.mark.parametrize("supervise_merges", [False, True])
def test_a_live_finish_gets_the_verdict_and_target_it_had_as_a_candidate(supervise_merges) -> None:
    plans = _sibling_plans()
    [dispatch] = _run(plans, supervise_merges=supervise_merges).dispatches
    [live] = _run(plans, supervise_merges=supervise_merges, live=(dispatch.key,)).live_finishes
    assert (live.key, live.path, live.auto_merge, live.merge_target) == (
        dispatch.key,
        dispatch.slug,
        dispatch.auto_merge,
        dispatch.merge_target,
    )
