import difflib
import inspect
from datetime import date

import pytest
from okf_io import Bundle, parse
from work_helpers import make_item
from work_tracker_okf.advance import AdvancePlan, FieldChange, advance, apply
from work_tracker_okf.decisions import HoldFact
from work_tracker_okf.dependencies import DependencyEdge
from work_tracker_okf.items import load_items
from work_tracker_okf.pipeline import PACKAGED_DEFINITION, STAGE_TABLE, PipelineDefinition, parse_path_rules
from work_tracker_okf.vocabulary import EFFORTS
from work_tracker_okf.workflow import RouteResult, Transition

TODAY = date(2026, 8, 10)


@pytest.mark.parametrize(
    "actual, expected, refused",
    [
        (None, "none", False),
        (None, "design", True),
        ("design", "none", True),
        ("design", "design", False),
        ("plan", "design", True),
        ("plan", None, False),
    ],
)
def test_expected_phase_distinguishes_unchecked_and_absent(actual, expected, refused):
    item = make_item("work/feature-phase", phase=actual, effort="medium")
    plan = advance((item,), item.path, today=TODAY, expected_phase=expected)
    assert plan.refusal == ("phase-mismatch" if refused else None)
    if refused:
        assert plan.changes == ()
        assert plan.stamp_source is None and not plan.sync_plan_table
        assert plan.trigger is None
        assert str(expected) in plan.detail
        assert (actual or "none") in plan.detail


@pytest.mark.parametrize("expected", ["design", "execute"])
def test_phase_mismatch_precedes_effort_and_return_requirements(expected):
    item = make_item("work/bug-phase", type="Bug", phase="finish")
    plan = advance((item,), item.path, today=TODAY, expected_phase=expected, return_=True)
    assert plan.refusal == "phase-mismatch"
    assert plan.changes == ()


def test_matching_finish_can_return_and_matching_invalid_values_keep_refusal():
    item = make_item("work/bug-phase", type="Bug", phase="finish")
    assert advance((item,), item.path, today=TODAY, expected_phase="finish", return_=True).refusal is None
    assert (
        advance((item,), item.path, today=TODAY, expected_phase="finish", return_=True, resolved_in="pr-1").refusal
        == "return-not-available"
    )


def test_expected_phase_does_not_override_missing_or_unreadable_path():
    assert advance((), "work/missing", today=TODAY, expected_phase="design").refusal == "unknown-path"
    assert (
        advance(
            (),
            "work/unreadable",
            today=TODAY,
            expected_phase="design",
            unreadable={"work/unreadable.md": "decode failed"},
        ).refusal
        == "unreadable-member"
    )


def test_phase_mismatch_precedes_unsized_bug_effort_requirement():
    item = make_item("work/bug-phase", type="Bug", phase="design")
    assert advance((item,), item.path, today=TODAY, expected_phase="plan").refusal == "phase-mismatch"


def _plan_for(items, path, **kwargs) -> AdvancePlan:
    return advance(items, path if path.startswith("work/") else f"work/{path}", today=TODAY, **kwargs)


def _keys(plan: AdvancePlan) -> list[str]:
    return [change.key for change in plan.changes]


def test_design_completion_without_effort_is_refused_and_writes_nothing() -> None:
    plan = _plan_for([make_item("bug", type="Bug", phase="design", work_status="open")], "bug")
    assert plan.refusal == "effort-required"
    assert plan.changes == ()
    assert plan.route.on_complete is not None and plan.route.on_complete.phase is None


@pytest.mark.parametrize(("effort", "phase"), [("small", "execute"), ("large", "plan")])
def test_design_completion_with_effort_resolves_next_phase(effort: str, phase: str) -> None:
    plan = _plan_for([make_item("bug", type="Bug", phase="design", work_status="open")], "bug", effort=effort)
    assert plan.refusal is None
    assert {change.key: change.after for change in plan.changes}["phase"] == phase


def test_a_small_bug_leaving_design_lands_at_execute_accepted() -> None:
    """Plan is skipped, so nothing else would mark the item `accepted`; left
    `open`, orchestrate reads it as one whose execute stage already started."""
    items = [make_item("bug", type="Bug", phase="design", work_status="open")]
    plan = _plan_for(items, "bug", effort="xtra-small")
    assert plan.refusal is None
    document = parse("---\ntype: Bug\nwork_status: open\nphase: design\n---\n\nbody\n")
    apply(document, plan)
    data = document.fm_data()
    assert (data["phase"], data["work_status"]) == ("execute", "accepted")


def test_feature_with_open_children_cannot_finish_execute() -> None:
    child_path = "work/feature-x/children/bug-y"
    parent = make_item(
        "work/feature-x",
        type="Feature",
        phase="execute",
        work_status="in-progress",
        owner="me",
        child_paths=(child_path,),
    )
    child = make_item(
        child_path,
        type="Bug",
        work_status="open",
        parent_path=parent.path,
        ancestor_paths=(parent.path,),
    )
    plan = _plan_for((parent, child), parent.path)
    assert plan.refusal == "children-open"
    assert plan.detail == f"waiting on descendants: {child_path}"


def test_childless_feature_completes_execute() -> None:
    item = make_item("work/feature-x", type="Feature", phase="execute", work_status="in-progress", owner="me")
    plan = _plan_for((item,), item.path)
    assert plan.refusal is None
    assert {change.key: change.after for change in plan.changes}["phase"] == "finish"


def test_release_finish_requires_released_at():
    item = make_item("work/release-cutover", type="Release", phase="finish", work_status="in-progress")
    plan = advance((item,), item.path, today=TODAY)
    assert plan.refusal == "released-at-required"


def test_release_finish_records_released_at_and_resolves():
    item = make_item("work/release-cutover", type="Release", phase="finish", work_status="in-progress")
    released_at = date(2026, 8, 9)
    plan = advance((item,), item.path, today=TODAY, released_at=released_at)
    assert plan.refusal is None
    assert FieldChange("work_status", "in-progress", "resolved") in plan.changes
    assert FieldChange("released_at", None, released_at) in plan.changes


# --- a stamped parent resolves only with a resolution ref (D-002) ---------

_STAMP = {"affects": ("packages/x",)}


def _stamped(type_: str, **overrides):
    return make_item(
        "work/parent-int", type=type_, phase="finish", work_status="in-progress", **{**_STAMP, **overrides}
    )


def test_a_stamped_epic_cannot_finish_without_a_resolution_ref():
    item = _stamped("Epic")
    plan = advance((item,), item.path, today=TODAY)
    assert plan.refusal == "resolved-in-required"
    assert plan.changes == ()


def test_a_stamped_epic_resolves_with_a_resolution_ref():
    item = _stamped("Epic")
    plan = advance((item,), item.path, today=TODAY, resolved_in="abc1234")
    assert plan.refusal is None
    assert FieldChange("phase", "finish", "done") in plan.changes
    assert FieldChange("work_status", "in-progress", "resolved") in plan.changes
    assert FieldChange("resolved_in", None, "abc1234") in plan.changes


def test_an_unstamped_epic_still_resolves_with_nothing_supplied():
    item = make_item("work/parent-int", type="Epic", phase="finish", work_status="in-progress")
    plan = advance((item,), item.path, today=TODAY)
    assert plan.refusal is None
    assert FieldChange("work_status", "in-progress", "resolved") in plan.changes
    assert "resolved_in" not in _keys(plan)


def test_a_stamped_release_refuses_its_missing_date_first():
    item = _stamped("Release")
    plan = advance((item,), item.path, today=TODAY)
    assert plan.refusal == "released-at-required"
    assert plan.changes == ()


def test_a_stamped_release_with_a_date_still_needs_a_resolution_ref():
    item = _stamped("Release")
    plan = advance((item,), item.path, today=TODAY, released_at=date(2026, 8, 9))
    assert plan.refusal == "resolved-in-required"
    assert plan.changes == ()


def test_a_stamped_release_resolves_with_its_date_and_a_resolution_ref():
    item = _stamped("Release")
    released_at = date(2026, 8, 9)
    plan = advance((item,), item.path, today=TODAY, released_at=released_at, resolved_in="abc1234")
    assert plan.refusal is None
    assert FieldChange("phase", "finish", "done") in plan.changes
    assert FieldChange("work_status", "in-progress", "resolved") in plan.changes
    assert FieldChange("released_at", None, released_at) in plan.changes
    assert FieldChange("resolved_in", None, "abc1234") in plan.changes


@pytest.mark.parametrize("type_", ["Epic", "Release"])
def test_a_stamped_parent_with_an_open_child_is_blocked_not_resolved(type_: str):
    child_path = "work/parent-int/children/bug-late"
    parent = _stamped(type_, child_paths=(child_path,))
    child = make_item(
        child_path,
        type="Bug",
        parent_path=parent.path,
        ancestor_paths=(parent.path,),
        work_status="open",
        phase="execute",
    )
    plan = advance((parent, child), parent.path, today=TODAY, resolved_in="abc1234", released_at=TODAY)
    assert plan.refusal == "blocked"
    assert child.path in plan.detail
    assert plan.changes == ()


@pytest.mark.parametrize("type_", ["Epic", "Release"])
@pytest.mark.parametrize("has_branch", [False, True])
def test_a_parent_with_an_open_grandchild_is_blocked_regardless_of_branch_ownership(type_: str, has_branch: bool):
    child_path = "work/parent-int/children/feature-done"
    grandchild_path = f"{child_path}/children/bug-late"
    parent = _stamped(type_, affects=_STAMP["affects"] if has_branch else (), child_paths=(child_path,))
    child = make_item(
        child_path,
        type="Feature",
        parent_path=parent.path,
        ancestor_paths=(parent.path,),
        child_paths=(grandchild_path,),
        work_status="resolved",
        phase="done",
    )
    grandchild = make_item(
        grandchild_path,
        type="Bug",
        parent_path=child.path,
        ancestor_paths=(parent.path, child.path),
        work_status="open",
        phase="execute",
    )
    plan = advance((parent, child, grandchild), parent.path, today=TODAY, resolved_in="abc1234", released_at=TODAY)
    assert plan.refusal == "blocked"
    assert grandchild.path in plan.detail
    assert plan.changes == ()
    assert plan.route is not None
    assert plan.route.dispatch is None
    assert plan.route.on_complete is None
    assert plan.route.repair == Transition(phase="execute", work_status="in-progress")


@pytest.mark.parametrize("type_", ["Epic", "Release"])
@pytest.mark.parametrize("has_branch", [False, True])
@pytest.mark.parametrize("return_", [False, True])
def test_a_held_parent_cannot_finish_or_return_regardless_of_branch_ownership(
    type_: str, has_branch: bool, return_: bool
):
    item = _stamped(type_, affects=_STAMP["affects"] if has_branch else ())
    hold = HoldFact(item.path, "D-009", "skip", "finish")
    plan = advance(
        (item,),
        item.path,
        today=TODAY,
        hold=hold,
        return_=return_,
        resolved_in=None if return_ else "abc1234",
        released_at=TODAY,
    )
    assert plan.refusal == "blocked"
    assert "open decision D-009 (skip)" in plan.detail
    assert plan.changes == ()


# --- refusals -------------------------------------------------------------


def test_an_unknown_path_is_refused():
    plan = _plan_for([make_item("a")], "b")
    assert plan.refusal == "unknown-path"
    assert plan.changes == ()


def test_an_unreadable_member_is_refused_with_the_reason_named():
    plan = _plan_for([make_item("a")], "b", unreadable={"work/b.md": "could not be read: [Errno 13] Permission denied"})
    assert plan.refusal == "unreadable-member"
    assert "work/b.md" in plan.detail
    assert "Permission denied" in plan.detail
    assert plan.changes == ()


def test_a_genuinely_missing_path_still_refuses_unknown_path_even_with_unreadable_present():
    plan = _plan_for(
        [make_item("a")], "b", unreadable={"work/other.md": "could not be read: [Errno 13] Permission denied"}
    )
    assert plan.refusal == "unknown-path"
    assert plan.changes == ()


def test_a_blocked_route_is_refused_with_the_blockers_as_detail():
    plan = _plan_for([make_item("a", type="Widget")], "a")
    assert plan.refusal == "blocked"
    assert "Widget" in plan.detail


@pytest.mark.parametrize(
    ("phase", "work_status", "kwargs"),
    [
        (None, "open", {}),
        ("design", "open", {}),
        ("finish", "in-progress", {"return_": True}),
    ],
)
def test_advance_refuses_a_held_item_in_every_mode(phase, work_status, kwargs) -> None:
    item = make_item("work/feature-a", type="Feature", phase=phase, work_status=work_status, effort="medium")
    assert advance((item,), item.path, today=TODAY, **kwargs).refusal is None
    hold = HoldFact(item.path, "D-003", "skip", phase or "entry")
    plan = advance((item,), item.path, today=TODAY, hold=hold, **kwargs)
    assert plan.refusal == "blocked"
    assert "open decision D-003 (skip) holds work/feature-a" in plan.detail
    assert plan.changes == ()


def test_advance_only_blocks_at_the_dependency_edge_phase() -> None:
    dependency = make_item("dep", phase="design", work_status="in-progress")
    edge = DependencyEdge("work/dep", blocks="execute", needs="resolved")
    before_gate = _plan_for([make_item("feature", phase="plan", dependency_edges=(edge,)), dependency], "feature")
    at_gate = _plan_for([make_item("feature", phase="execute", dependency_edges=(edge,)), dependency], "feature")
    assert before_gate.refusal is None
    assert at_gate.refusal == "blocked"


def test_advance_refuses_a_satisfied_but_invalid_parent_dependency() -> None:
    items = [
        make_item("parent", type="Epic", work_status="resolved"),
        make_item(
            "parent/children/child",
            parent_path="work/parent",
            ancestor_paths=("work/parent",),
            phase="execute",
            dependency_edges=(DependencyEdge("work/parent", "execute", "resolved"),),
        ),
    ]
    plan = _plan_for(items, "work/parent/children/child")
    assert plan.refusal == "blocked"
    assert "targets-parent" in plan.detail


def test_a_satisfied_gate_with_nothing_to_advance_is_still_advanceable():
    """An epic whose children are all terminal has an on_complete: it is a
    satisfied gate, not a refusal."""
    items = [
        make_item(
            "epic",
            type="Epic",
            phase="execute",
            work_status="accepted",
            child_paths=("work/epic/children/kid",),
        ),
        make_item(
            "epic/children/kid",
            parent_path="work/epic",
            ancestor_paths=("work/epic",),
            work_status="resolved",
        ),
    ]
    plan = _plan_for(items, "epic")
    assert plan.refusal is None
    assert plan.transition == Transition(phase="finish")


def test_a_route_with_no_transition_at_all_is_nothing_to_advance():
    """An epic at execute with no children blocks; an epic at design-with-no-
    fork does not exist -- the reachable no-transition shape is the terminal
    one, which validation lets through and the table answers with blockers.
    The synthetic case here is a design-stage dispatch whose on_complete is
    present, so use the plan-stage gate instead: an epic at execute with open
    children reports `blocked`, and only a hand-built RouteResult reaches
    `nothing-to-advance`. Assert it through the public path that can:
    a TestGap at entry with no effort."""
    plan = _plan_for([make_item("gap", type="TestGap")], "gap")
    assert plan.refusal == "blocked"
    assert "effort required" in plan.detail


def test_the_design_complete_fork_refuses_without_an_effort():
    plan = _plan_for([make_item("bug", type="Bug", phase="design")], "bug")
    assert plan.refusal == "effort-required"
    assert plan.changes == ()


@pytest.mark.parametrize("kind", ["Epic", "Release", "Feature", "Bug", "Spike", "TechDebt"])
def test_unsized_design_completion_refuses_before_changes(kind: str) -> None:
    item = make_item("work/unsized", type=kind, phase="design", effort=None)
    plan = _plan_for((item,), item.path)
    assert plan.refusal == "effort-required"
    assert plan.changes == ()
    assert plan.stamp_source is None and plan.trigger is None


@pytest.mark.parametrize("effort", sorted(EFFORTS))
@pytest.mark.parametrize("source", ["stored", "supplied"])
@pytest.mark.parametrize("kind", ["Feature", "Bug", "TechDebt"])
def test_valid_effort_allows_design_completion(kind: str, source: str, effort: str) -> None:
    item = make_item("work/sized", type=kind, phase="design", effort=effort if source == "stored" else None)
    plan = _plan_for((item,), item.path, **({"effort": effort} if source == "supplied" else {}))
    assert plan.refusal is None
    assert plan.transition is not None
    expected = "execute" if kind in {"Bug", "TechDebt"} and effort in {"xtra-small", "small"} else "plan"
    assert plan.transition.phase == expected
    assert plan.transition.document_status == "stable"
    assert ("effort" in _keys(plan)) is (source == "supplied")


@pytest.mark.parametrize("source", ["stored", "supplied"])
def test_invalid_effort_is_blocked_by_validation(source: str) -> None:
    item = make_item("work/invalid-size", phase="design", effort="huge" if source == "stored" else None)
    plan = _plan_for((item,), item.path, **({"effort": "huge"} if source == "supplied" else {}))
    assert plan.refusal == "blocked"
    assert "effort 'huge' not in" in plan.detail
    assert "artifact-missing" not in plan.detail
    assert plan.changes == ()


def test_a_phase_none_completion_is_refused_even_without_requires(monkeypatch):
    """A derived fork cannot write a completion before effort resolves its path."""
    stripped = RouteResult(
        dispatch=None,
        reason="synthetic: requires stripped",
        on_complete=Transition(phase=None),
    )
    monkeypatch.setattr("work_tracker_okf.advance.route", lambda state, **_: stripped)
    plan = _plan_for([make_item("bug", type="Bug", phase="design")], "bug")
    assert plan.refusal == "attribute-required"
    assert plan.changes == ()


def test_blast_radius_completion_fork_names_the_required_attribute() -> None:
    definition = PipelineDefinition(
        STAGE_TABLE,
        parse_path_rules(
            [
                {"name": "default", "match": {}, "stages": ["design", "plan", "execute", "finish"]},
                {"name": "wide", "match": {"blast_radius": "system"}, "stages": ["design", "execute", "finish"]},
            ],
            source="custom",
        ),
        PACKAGED_DEFINITION.artifacts,
    )
    item = make_item("work/feature-x", type="Feature", phase="design", effort="large")
    plan = advance((item,), item.path, today=TODAY, definition=definition)
    assert plan.refusal == "attribute-required"
    assert "blast_radius" in plan.detail
    assert plan.changes == ()


def test_a_route_with_no_transition_at_all_refuses_nothing_to_advance(monkeypatch):
    """A RouteResult with no blockers and no dispatch/complete transition is
    unreachable through the public route() table by construction; only a
    synthetic case reaches nothing-to-advance."""
    synthetic = RouteResult(dispatch=None, reason="synthetic")
    monkeypatch.setattr("work_tracker_okf.advance.route", lambda state, **_: synthetic)
    plan = _plan_for([make_item("bug", type="Bug", phase="design")], "bug")
    assert plan.refusal == "nothing-to-advance"
    assert plan.changes == ()


def test_an_owner_is_required_to_start_execution():
    plan = _plan_for([make_item("feat", phase="execute", work_status="accepted")], "feat")
    assert plan.refusal == "owner-required"
    assert plan.changes == ()


def test_an_owner_already_on_the_page_satisfies_the_requirement():
    items = [make_item("feat", phase="execute", work_status="accepted", owner="human:pat")]
    assert _plan_for(items, "feat").refusal is None


def test_resolved_in_is_required_to_finish():
    plan = _plan_for([make_item("feat", phase="finish", work_status="in-progress")], "feat")
    assert plan.refusal == "resolved-in-required"


def test_open_children_refuse_a_feature_finishing():
    items = [
        make_item(
            "feat",
            type="Feature",
            phase="finish",
            work_status="in-progress",
            child_paths=("work/feat/children/kid",),
        ),
        make_item(
            "feat/children/kid",
            parent_path="work/feat",
            ancestor_paths=("work/feat",),
            work_status="open",
        ),
    ]
    plan = _plan_for(items, "feat")
    assert plan.refusal == "children-open"
    assert "kid" in plan.detail
    assert plan.changes == ()


def test_open_grandchildren_refuse_a_parent_finishing():
    items = [
        make_item(
            "feat",
            type="Feature",
            phase="finish",
            work_status="in-progress",
            child_paths=("work/feat/children/child",),
        ),
        make_item(
            "feat/children/child",
            type="Feature",
            parent_path="work/feat",
            ancestor_paths=("work/feat",),
            work_status="resolved",
            child_paths=("work/feat/children/child/children/grandchild",),
        ),
        make_item(
            "feat/children/child/children/grandchild",
            parent_path="work/feat/children/child",
            ancestor_paths=("work/feat", "work/feat/children/child"),
            work_status="open",
        ),
    ]
    plan = _plan_for(items, "feat")
    assert plan.refusal == "children-open"
    assert "grandchild" in plan.detail
    assert plan.changes == ()


def test_every_refusal_carries_an_empty_change_list():
    """What makes `apply` inherently safe: there is nothing to write."""
    cases = [
        ([make_item("a")], "b"),
        ([make_item("a", type="Widget")], "a"),
        ([make_item("bug", type="Bug", phase="design")], "bug"),
        ([make_item("feat", phase="execute", work_status="accepted")], "feat"),
        ([make_item("feat", phase="finish", work_status="in-progress")], "feat"),
    ]
    for items, path in cases:
        plan = _plan_for(items, path)
        assert plan.refusal is not None, path
        assert plan.changes == ()
        assert plan.changed is False
        assert plan.diff()


# --- the change list ------------------------------------------------------


def test_entry_plans_the_dispatch_transition_and_stamps_updated():
    plan = _plan_for([make_item("feat", opened="2026-01-01", updated="2026-01-01")], "feat")
    assert plan.refusal is None
    assert _keys(plan) == ["phase", "updated"]
    assert plan.changes[0] == FieldChange("phase", None, "design")
    assert plan.changes[-1] == FieldChange("updated", "2026-01-01", TODAY)


def test_the_flags_are_planned_in_the_documented_key_order():
    items = [make_item("gap", type="TestGap", status="draft", updated="2026-01-01")]
    plan = _plan_for(items, "gap", effort="small", owner="human:pat")
    assert _keys(plan) == ["phase", "work_status", "status", "effort", "owner", "updated"]


def test_a_value_already_at_its_target_is_not_a_change():
    """Writing an already-stable `status` is a no-op the plan reports as no
    change."""
    items = [make_item("gap", type="TestGap", status="stable", updated="2026-01-01")]
    plan = _plan_for(items, "gap", effort="small", owner="human:pat")
    assert "status" not in _keys(plan)


def test_a_same_day_advance_leaves_updated_alone():
    items = [make_item("feat", updated=TODAY.isoformat())]
    plan = _plan_for(items, "feat")
    assert "updated" not in _keys(plan)


def test_the_stamp_and_the_table_sync_stay_unresolved_requests():
    """Child 3 imports nothing of child 2's: the sources[] stamp and the plan
    row are handed onward, not applied."""
    plan = _plan_for([make_item("feat", type="Feature", phase="plan")], "feat")
    assert plan.stamp_source == "plan"
    assert plan.sync_plan_table is True
    assert "sources" not in _keys(plan)


# --- apply ----------------------------------------------------------------


def _document(bundle: Bundle, concept_id: str):
    document = bundle.concept(concept_id)
    assert document is not None
    return document


def _diff(before: str, after: str) -> list[str]:
    return [
        line
        for line in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0)
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    ]


def test_apply_on_a_refusal_writes_nothing(minimal_bundle: Bundle):
    document = _document(minimal_bundle, "work/bug-gamma")
    before = document.serialize()
    plan = _plan_for(load_items(minimal_bundle), "bug-gamma")
    assert plan.refusal == "blocked"
    with pytest.raises(AssertionError):
        apply(document, plan)
    assert document.serialize() == before


def test_apply_touches_only_the_keys_the_transition_names(minimal_bundle: Bundle):
    """The acceptance property, asserted against the whole serialized diff --
    a weaker assertion would let a ruamel dialect quirk rewrite a neighbouring
    key on every advance and never be noticed."""
    items = [make_item("tech-debt-delta", type="TechDebt", updated="2026-01-01")]
    document = parse("---\ntype: TechDebt\nwork_status: open\nupdated: 2026-01-01\n---\n\nbody\n")
    before = document.serialize()
    plan = _plan_for(items, "tech-debt-delta")
    assert plan.refusal is None
    apply(document, plan)
    changed = {line[1:].split(":")[0].strip() for line in _diff(before, document.serialize())}
    assert changed == {key for key in _keys(plan)} | {"updated"} - {""}


def test_updated_is_written_bare_not_quoted(minimal_bundle: Bundle):
    """A `str` that would re-parse as a date comes back quoted; a `date` does
    not, and every authored page in this lane is bare."""
    items = [make_item("tech-debt-delta", type="TechDebt", updated="2026-01-01")]
    document = parse("---\ntype: TechDebt\nwork_status: open\nupdated: 2026-01-01\n---\n\nbody\n")
    apply(document, _plan_for(items, "tech-debt-delta"))
    assert "updated: 2026-08-10" in document.serialize()
    assert "updated: '2026-08-10'" not in document.serialize()


def test_status_is_inserted_after_tags_while_phase_appends(minimal_bundle: Bundle):
    """`status` is in okf-io's PREFERRED_KEY_ORDER; `phase` is not."""
    items = [make_item("test-gap-epsilon", type="TestGap", effort="small", status="draft")]
    document = parse("---\ntype: TestGap\ntags: [fixture]\nwork_status: open\n---\n\nbody\n")
    plan = _plan_for(items, "test-gap-epsilon", owner="human:pat")
    apply(document, plan)
    lines = [line.split(":")[0] for line in document.serialize().splitlines() if ":" in line]
    assert lines.index("status") == lines.index("tags") + 1
    assert lines.index("phase") > lines.index("status")


def test_a_design_skipping_test_gap_reaches_stable(minimal_bundle: Bundle):
    """W-D's exemption must not outlive design: the item that skipped design
    is exactly the item that would otherwise keep it forever."""
    items = [make_item("gap", type="TestGap", status="draft", effort="small")]
    document = parse("---\ntype: TestGap\nstatus: draft\n---\n\nbody\n")
    plan = _plan_for(items, "gap", owner="human:pat")
    apply(document, plan)
    assert document.fm_data()["status"] == "stable"


def test_a_page_that_fails_validation_never_reaches_document_set(minimal_bundle: Bundle):
    """`bug-broken-eta` projects with type='' and work_status='', which fails
    validation row 1. The refusal is data; the raise is unreachable."""
    items = load_items(minimal_bundle)
    plan = _plan_for(items, "bug-broken-eta")
    assert plan.refusal == "blocked"
    assert plan.changes == ()


def test_apply_raises_nothing_of_its_own_on_an_unparseable_document():
    """`Document.set` raises on a document that failed to parse -- the only
    raise anywhere on this path. A refused plan never gets there."""
    document = parse("---\n: :\nbroken\n---\n\nbody\n")
    plan = _plan_for([make_item("a")], "b")
    assert plan.refusal == "unknown-path"
    with pytest.raises(AssertionError):
        apply(document, plan)


def test_advance_has_no_placement_parameters() -> None:
    parameters = inspect.signature(advance).parameters
    assert "worktree" not in parameters
    assert "branch" not in parameters


def test_advance_without_provenance_keywords_changes_nothing_extra() -> None:
    items = (make_item("x", type="Feature", work_status="open", phase="design", effort="medium"),)
    assert "worktree" not in _keys(_plan_for(items, "x"))
    assert "branch" not in _keys(_plan_for(items, "x"))


def test_start_sha_kept_on_any_advance() -> None:
    items = (
        make_item("x", type="Feature", work_status="in-progress", phase="execute", effort="medium", start_sha="a" * 40),
    )
    plan = _plan_for(items, "x")
    assert not any(change.key == "start_sha" for change in plan.changes)


# --- the way home ---------------------------------------------------------


def test_returning_an_item_at_finish_plans_the_way_back_to_execute():
    item = make_item("work/feature-a", phase="finish", work_status="in-progress")
    plan = advance((item,), item.path, today=TODAY, return_=True)
    assert plan.refusal is None
    assert plan.transition == Transition(phase="execute", work_status="in-progress")
    assert FieldChange("phase", "finish", "execute") in plan.changes


def test_returning_an_item_that_is_not_at_finish_is_refused():
    item = make_item("work/feature-a", phase="execute", work_status="in-progress")
    plan = advance((item,), item.path, today=TODAY, return_=True)
    assert plan.refusal == "return-not-available"
    assert plan.changes == ()


def test_returning_with_resolved_in_is_refused_rather_than_silently_ignored():
    item = make_item("work/feature-a", phase="finish", work_status="in-progress")
    plan = advance((item,), item.path, today=TODAY, return_=True, resolved_in="pr-1")
    assert plan.refusal == "return-not-available"
    assert "--resolved-in" in plan.detail


def test_returning_does_not_stamp_a_source_or_sync_a_plan_row():
    item = make_item("work/feature-a", phase="finish", work_status="in-progress")
    plan = advance((item,), item.path, today=TODAY, return_=True)
    assert plan.stamp_source is None
    assert plan.sync_plan_table is False


def test_the_refusal_vocabulary_carries_the_affects_coverage_reason() -> None:
    # The vocabulary is the CLI's rendering contract: `advance_payload` emits
    # `plan.refusal` verbatim, so a reason produced one band up must be a
    # declared member here or `mypy --strict` refuses the gate's return.
    import typing

    from work_tracker_okf.advance import RefusalReason

    assert "no-affects-touched" in typing.get_args(RefusalReason)
    assert "unreadable-member" in typing.get_args(RefusalReason)


def test_the_gate_vocabulary_is_closed_and_in_the_refusal_reason() -> None:
    import typing

    from work_tracker_okf.advance import BYPASS_REFUSALS, COMMIT_GATE_REFUSALS, GATE_REFUSALS, RefusalReason

    assert {
        "no-affects",
        "no-repo",
        "worktree-missing",
        "git-unavailable",
        "uncommitted-work",
        "range-unreadable",
        "no-commits",
        "no-affects-touched",
        "no-gate-receipt",
        "units-invalid",
        "units-command-failed",
        "no-gate-configured",
    } == COMMIT_GATE_REFUSALS
    assert {
        "gate-bypass-invalid",
        "gate-bypass-mismatch",
        "gate-bypass-unused",
        "gate-bypass-unrecorded",
    } == BYPASS_REFUSALS
    assert COMMIT_GATE_REFUSALS | BYPASS_REFUSALS | {"finish-incomplete", "schema-drift"} == GATE_REFUSALS
    assert "schema-drift" not in COMMIT_GATE_REFUSALS
    assert set(typing.get_args(RefusalReason)) >= GATE_REFUSALS


def test_receipt_gate_codes_are_gate_refusals() -> None:
    import typing

    from work_tracker_okf.advance import COMMIT_GATE_REFUSALS, GATE_REFUSALS, RefusalReason

    codes = {"no-gate-receipt", "no-gate-configured"}
    assert codes <= GATE_REFUSALS
    assert codes <= COMMIT_GATE_REFUSALS  # bypassable through --skip-gate
    assert codes <= set(typing.get_args(RefusalReason))


# --- which transition the plan picked (bug-transcript-capture-labels-the-wrong-phase) ---


def test_first_dispatch_is_a_dispatch_trigger():
    item = make_item("work/bug-a", type="Bug", phase=None, work_status="open", effort="medium")
    plan = advance((item,), item.path, today=TODAY)
    assert plan.refusal is None
    assert plan.transition is not None and plan.transition.phase == "design"
    assert plan.trigger == "dispatch"


def test_stage_exit_is_a_complete_trigger():
    item = make_item("work/bug-a", type="Bug", phase="plan", work_status="open", effort="medium")
    plan = advance((item,), item.path, today=TODAY)
    assert plan.refusal is None
    assert plan.transition is not None and plan.transition.phase == "execute"
    assert plan.trigger == "complete"


def test_return_is_a_return_trigger():
    item = make_item("work/bug-a", type="Bug", phase="finish", work_status="in-progress", effort="medium")
    plan = advance((item,), item.path, today=TODAY, return_=True)
    assert plan.refusal is None
    assert plan.trigger == "return"


def test_a_refusal_carries_no_trigger():
    plan = advance((), "work/nope", today=TODAY)
    assert plan.refusal == "unknown-path"
    assert plan.trigger is None


def test_plan_reconcile_completes_in_place_and_requests_stamp():
    item = make_item("a", type="Feature", phase="plan", effort="medium")
    plan = advance((item,), item.path, today=TODAY, expected_phase="plan", stale_spec=("x",))
    assert plan.refusal is None
    assert plan.transition == Transition(phase="plan", stamp_baseline=True)
    assert plan.stamp_baseline is True
    assert plan.trigger == "complete"
    assert _keys(plan) == ["updated"]


def test_design_completion_requests_stamp():
    item = make_item("a", type="Feature", phase="design", effort="medium")
    assert advance((item,), item.path, today=TODAY).stamp_baseline is True


def test_off_path_advance_repairs_phase_without_completing_the_skipped_stage():
    item = make_item("work/bug-x", type="Bug", phase="plan", effort="small")
    plan = advance((item,), item.path, today=TODAY, expected_phase="plan")
    assert plan.refusal is None
    assert plan.trigger == "repair"
    assert plan.transition == Transition(phase="execute")
    assert not plan.stamp_source and not plan.sync_plan_table and not plan.stamp_baseline
    assert {change.key for change in plan.changes} == {"phase", "updated"}
    # A stale caller and a held item cannot use repair to bypass their guards.
    assert advance((item,), item.path, today=TODAY, expected_phase="design").refusal == "phase-mismatch"
    assert advance((item,), item.path, today=TODAY, return_=True).refusal == "blocked"
    held = HoldFact(path=item.path, decision_id="D-001", shape="question", phase="plan")
    assert advance((item,), item.path, today=TODAY, hold=held).refusal == "blocked"


# --- a return for an epic reopened by later children ------------------------


def _reopened_epic():
    child_path = "work/parent-int/children/bug-late"
    parent = _stamped("Epic", child_paths=(child_path,))
    child = make_item(
        child_path,
        type="Bug",
        parent_path=parent.path,
        ancestor_paths=(parent.path,),
        work_status="open",
        phase="execute",
    )
    return parent, child


def test_a_reopened_epic_accepts_a_return():
    parent, child = _reopened_epic()
    plan = advance((parent, child), parent.path, today=TODAY, return_=True)
    assert plan.refusal is None
    assert plan.trigger == "return"
    assert FieldChange("phase", "finish", "execute") in plan.changes


def test_a_reopened_epic_without_return_is_still_blocked():
    parent, child = _reopened_epic()
    plan = advance((parent, child), parent.path, today=TODAY, resolved_in="abc1234")
    assert plan.refusal == "blocked"
    assert plan.changes == ()


def test_a_return_stays_refused_for_a_non_reopened_blocked_route():
    item = make_item("a", type="Widget", phase="finish")
    plan = advance((item,), item.path, today=TODAY, return_=True)
    assert plan.refusal == "blocked"


def test_router_repair_and_advance_return_agree_for_a_reopened_epic():
    parent, child = _reopened_epic()
    plan = advance((parent, child), parent.path, today=TODAY, return_=True)
    route = plan.route
    assert route is not None
    assert route.repair is not None
    assert route.repair == route.on_return
    assert plan.transition == route.on_return


def test_advance_threads_landed_code() -> None:
    child_path = "work/parent-int/children/bug-done"
    parent = _stamped("Epic", affects=("gw:workspace",), child_paths=(child_path,))
    child = make_item(
        child_path,
        type="Bug",
        parent_path=parent.path,
        ancestor_paths=(parent.path,),
        work_status="resolved",
        phase="done",
    )

    refused = advance((parent, child), parent.path, today=TODAY, landed_code=True)
    assert refused.refusal == "resolved-in-required"
    assert refused.changes == ()

    plan = advance((parent, child), parent.path, today=TODAY, landed_code=True, resolved_in="abc1234")
    assert plan.refusal is None
    assert FieldChange("phase", "finish", "done") in plan.changes
