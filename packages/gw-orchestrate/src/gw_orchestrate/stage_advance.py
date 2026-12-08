"""One stage completion: advance the item, then capture what the stage left.

Split out of `commands.py`, which held this shell and the IO-free planner in
one 1240-line file. The two halves share no module-level symbol — every name
here is an external import — so the seam was already there and this module
only states it. There is deliberately **no re-export from `commands.py`**: a
re-export would be a surface both the planner lane and the stage-gate lane
still have a reason to edit, which is exactly the collision the split removes.

Provenance never fails an advance. A `None` `results_path` or `pointer_path`
is a normal outcome, not an error. `pointer_path` is also `None` by design,
not degradation, on an exit or return transition -- only a `dispatch`
transition stamps the active-work pointer, since only that transition runs
at the start of the session it prepares.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import date
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import assert_never

from gw_kernel.workspace import anchor, provenance
from gw_kernel.workspace.bundle import load_workspace_bundle
from gw_kernel.workspace.commits import WorkspaceCommit, commit_mode, item_stem
from gw_kernel.workspace.dispatch_artifacts import routing_items
from gw_kernel.workspace.dispatch_config import load_dispatch_config
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.repos import (
    ItemRepo,
    declared_repositories,
    resolve_item_repo,
    resolve_repo,
)
from gw_kernel.workspace.work_schemas import drift_detail
from gw_pipeline.decision_owner import (
    DecisionOwner,
    decision_context,
    hold_for,
    hold_in,
    locked_decision_owner,
)
from gw_pipeline.execute_return import return_dispatch_admission
from gw_pipeline.finish import (
    descendant_receipt_repos,
    finish_read_guard,
    inspect_finish,
    resolve_finish_targets,
)
from gw_pipeline.landed import stale_spec_for
from gw_pipeline.mutate import Proposal, apply_proposal
from gw_pipeline.placement import Placement
from gw_pipeline.placement_resolve import item_placement
from gw_pipeline.transactions import MutationApplication
from okf_io import Bundle, parse
from work_tracker_okf import decisions as _decisions
from work_tracker_okf.advance import COMMIT_GATE_REFUSALS as COMMIT_GATE_REFUSALS
from work_tracker_okf.advance import ExpectedPhase as ExpectedPhase
from work_tracker_okf.advance import FieldChange, RefusalReason
from work_tracker_okf.advance import apply as apply_advance
from work_tracker_okf.affects import affects_drift, code_affects, plan_files
from work_tracker_okf.compose import AdvanceOutcome, advance_and_stamp, ensure_plan_row, stage_artifact_ref
from work_tracker_okf.decisions import HoldFact
from work_tracker_okf.items import IGNORE, WorkItem, is_commit_oid, load_items
from work_tracker_okf.mutation import DirectoryPrecondition, PlannedWrite, WorkMutationPlan
from work_tracker_okf.obligations import KEY, apply_obligations, plan_derive
from work_tracker_okf.paths import MANAGED_ARTIFACTS, artifact_ref, item_page
from work_tracker_okf.pipeline import PipelineDefinition, results_phases
from work_tracker_okf.results import render as render_results
from work_tracker_okf.returns import ExecuteReturn, apply_execute_return
from work_tracker_okf.sources import upsert
from work_tracker_okf.workflow import Blocker

from gw_orchestrate import execute_return as returns
from gw_orchestrate.gate_receipts import GateEvidence
from gw_orchestrate.stage_gate import GateBypass as GateBypass
from gw_orchestrate.stage_gate import _repo_name_of
from gw_orchestrate.stage_gate import evaluate as evaluate_gate

#: The phases whose *completion* produces a results stub. A design or plan
#: stage leaves an artifact of its own; the stage table's `results` column
#: identifies stages with a commit range worth summarizing.
RESULTS_PHASES: frozenset[str] = results_phases()


@dataclass(frozen=True, slots=True)
class StageAdvance:
    """What one stage completion did: the advance, plus its provenance.

    `results_path` and `pointer_path` are `None` for a dry run, for a refusal,
    when the stage produced nothing to capture (a non-code phase for
    `results_path`, a `done` landing or an exit or return transition for
    `pointer_path`), and whenever the corresponding capture degraded --
    provenance never fails an advance, so "nothing was written" is a normal
    outcome, not an error.

    `repo_note` carries the reason no code repo was resolved: `resolve_repo`'s
    note, or that several are declared and the cwd is in none of them. Named
    for exactly that and not for a general provenance log -- when it is set,
    every git-derived field above it is `None` for one known reason rather
    than for an unknown one.

    `warnings` carries four things. At `plan -> execute`, the advisory
    affects-drift check (plan-named files outside `affects`), on a dry run
    too. On a transition that stamps a spec baseline, that stamp's warnings.
    On a completed `execute`, the gate's note: either the workspace-only pass
    or the `gate receipt: <owner> run <id>` line with any receipt-read warnings
    joined onto it. On a live publish, `finish_obligations: coverage
    unreadable`. Gate *failures* are refusals, never warnings.
    """

    outcome: AdvanceOutcome
    results_path: Path | None = None
    pointer_path: Path | None = None
    repo_note: str | None = None
    application: MutationApplication | None = None
    warnings: tuple[str, ...] = ()
    gate_bypass: GateBypass | None = None
    gate_receipt: GateEvidence | None = None
    execute_return: returns.ReturnPlan | None = None

    @property
    def changed(self) -> bool:
        return self.outcome.changed


@dataclass(frozen=True, slots=True)
class AdvanceRequest:
    """What one stage completion was asked to do; `run_stage_advance` documents how it runs."""

    path: str
    """The item's extensionless bundle-relative canonical path."""
    today: date
    """The date the advance records; no step reads the clock."""
    expected_phase: ExpectedPhase | None = None
    effort: str | None = None
    owner: str | None = None
    resolved_in: str | None = None
    """The PR or commit ref; on `finish`, a verified finish receipt supplies it and a disagreeing value refuses."""
    released_at: date | None = None
    cwd: Path | None = None
    """Where the caller stands, read by the cwd matcher of the repository precedence under `repo`."""
    repo: Path | None = None
    """The code repository this advance reads. An explicit `repo` wins and skips resolution entirely.

    It defaults to `resolve_item_repo` rather than to the layout's `repo_root`: in a split topology -- the
    workspace and the code in different git repositories -- the walk-up resolves to the workspace's own repo,
    and `results_facts` then degrades to `None` without a word. Precedence otherwise (`_resolve_repo`): the
    item's own `repo:` (or an ancestor's) wins first, then `repo_name`, then the cwd matcher -- one declared
    repo, or none, is `resolve_repo`'s answer; several are narrowed to the one `cwd`'s repository belongs to,
    and none at all when it belongs to none. Placement is never inferred from cwd: `item_placement` computes
    it. Postcondition validation checks `affects` against every declared repo, except under an explicit `repo`,
    which is then the only root it gets.
    """
    repo_name: str | None = None
    """A declared repository's name, ahead of the cwd matcher in the precedence under `repo`.

    The cwd matcher never refuses -- a resolved-`None` repo comes back as a `repo_note`, not an error. But the
    chain above it does refuse: a `WorkspaceError` naming the item is raised when the chain's `repo:` names an
    undeclared repository, or when `repo_name` conflicts with a `repo:` the chain already set -- deliberately,
    even for a vault-only transition that touches no code at all.
    """
    return_: bool = False
    """Walk the routing table's one backwards transition, `finish -> execute`.

    It writes no results stub: a return is not a stage completion, and a `finish` stub for a stage that is
    being reopened would claim work nobody did.
    """
    return_scope: tuple[str, ...] = ()
    """The work the returned execute must do, else the `origin: coverage` finish obligations; needs `return_`."""
    skip_gate: str | None = None
    """Bypass one execute -> finish gate refusal, attributed.

    It is accepted only when this invocation's gate refuses with exactly that code; the gate then stops there,
    so signals after the bypassed one are not evaluated -- the ledger entry says which code was bypassed and
    why. Validation refusals, in order: a missing or blank `skip_reason` or `actor`, or a code outside
    `COMMIT_GATE_REFUSALS` -> `gate-bypass-invalid`; no execute -> finish gate on this advance, or the gate
    passed -> `gate-bypass-unused`; a different refusal -> `gate-bypass-mismatch`; a ledger plan refusal ->
    `gate-bypass-unrecorded`. The ledger entry (in the decision owner's ledger) and the phase transition are
    one `WorkMutationPlan`, so a failed apply writes neither.
    """
    skip_reason: str | None = None
    actor: str | None = None
    dry_run: bool = True
    """okf-io's writer default throughout this workspace: plan and write nothing -- not the page, not the stub,
    not the pointer.

    The commit gate evaluates on a dry run too and reports its refusal, but a dry run writes nothing.
    """


def run_stage_advance(
    layout: WorkspaceLayout,
    request: AdvanceRequest,
    *,
    before_apply: Callable[[StageAdvance], None] | None = None,
) -> StageAdvance:
    """Complete one stage: advance the item and capture what the stage left.

    Advance never writes placement. The commit gate and the results stub read it
    from `item_placement`: the computed worktree and parent branch, with a
    legacy stamp winning when one is present.

    The commit gate measures the item's own commits (`<parent>..HEAD`, merges
    excluded) in its computed worktree. The results stub's execute baseline is
    the item's recorded `start_sha`, else derived by
    `workspace.anchor.phase_start_sha` -- merge-base first, then the spec's own
    arms. At `finish` it derives nothing: a derived range there sweeps in the
    whole execute range, and a finish report claiming work it did not do is
    exactly what this pipeline exists to prevent.

    `schema-drift` refuses installed work-schema differences before the
    callback, commit gate or any write; recovery is an explicit schema refresh,
    never `--skip-gate`.

    `before_apply`, when supplied on a live call, inspects the actual candidate
    with application fields empty before any domain write. Raising aborts the
    call; exceptions propagate. The callback must not mutate the candidate or
    workspace. Dry runs never invoke it. Omitting it preserves CLI behavior.

    The callback sees the routed advance before the commit gate. That gate may
    still refuse or add diagnostics; it cannot select a different transition
    after validation.

    A live advance of an item the bundle holds runs the read, hold resolution,
    routing, `before_apply`, the commit gate and mutation under the decision
    owner's lock. Two kinds of live call are answered by the unlocked path
    instead. An advance of an item the bundle does not hold is routed there to
    a refusal; `before_apply` still sees that refused candidate, unless the call
    is a return or passes `return_scope` without `return_`. A return is first
    previewed there, and a refused preview is the answer, which `before_apply`
    never sees.

    Dry runs resolve holds without locking except for receipt-guarded finish
    verification. On win32, `okf_ext.locking` gives up after ten one-second
    retries and raises `OSError` naming the lock; the CLI reports it as `io`.

    Raises:
        WorkspaceError: dispatch rules are missing or malformed, or repository
        selection is invalid. Dispatch failures occur before mutation.
    """
    path = request.path
    dry_run, return_ = request.dry_run, request.return_
    definition = load_dispatch_config(layout).definition
    bundle = load_workspace_bundle(layout, ignore=IGNORE)
    items = load_items(bundle)
    receipt_finish = any(
        item.path == path and item.phase == "finish" and _has_finish_target(layout, items, path) for item in items
    )
    if (dry_run and (return_ or not receipt_finish)) or return_ or not any(item.path == path for item in items):
        hold = hold_for(items, bundle.root, path) if dry_run else None
        preview = _advance(
            _Snapshot(layout, definition, bundle, items, hold, None),
            replace(request, dry_run=dry_run or return_),
            before_apply,
        )
        if dry_run or not return_ or preview.outcome.plan.refusal is not None:
            return preview
    # A live return previews without writes, then re-plans under admission and
    # decision ownership. Admission precedes the decision lock: dispatch retains
    # it across Orca effects while its short placement/journal writers take the
    # decision lock independently. The read-only preview keeps ordinary input
    # refusals free of admission files.
    # The whole read -> route -> gate -> write sequence shares hold filing's
    # owner lock. A waiting writer sees the hold or phase the first committed.
    # Release only after apply_proposal (and the pointer write) returns.
    if not dry_run:
        commit_mode(layout)
    needs_admission = return_ or any(
        item.path == path and item.execute_return is not None and item.execute_return.active for item in items
    )
    admission = return_dispatch_admission(layout, path) if needs_admission and not dry_run else nullcontext()
    with admission, locked_decision_owner(layout, path) as context:
        current_item = context.items.by_path.get(path)
        if (
            not dry_run
            and not needs_admission
            and current_item is not None
            and current_item.execute_return is not None
            and current_item.execute_return.active
        ):
            raise WorkspaceError("execute return admission changed; inspect and retry")
        completion_lock = (
            returns.completion_locks(layout, context.items.by_path[path])
            if not dry_run and not return_
            else nullcontext(False)
        )
        with completion_lock as return_locked:
            if return_locked:
                # Reload after acquiring the bundle lock; the decision owner
                # remains held, and every preimage now belongs to this snapshot.
                fresh_context = decision_context(layout, path)
                if fresh_context.owner != context.owner:
                    raise WorkspaceError("decision owner changed; inspect and retry")
                context = fresh_context
            snapshot = _Snapshot(
                layout, definition, context.bundle, context.items, hold_in(context, path), context.owner
            )
            return _advance(snapshot, request, before_apply)


_NO_CODE_BASELINE = "spec baseline: no code sha resolvable; landed-since will be unavailable"


def _baseline_stamp(
    layout: WorkspaceLayout,
    item: WorkItem,
    repo: Path | None,
    cwd: Path | None,
    bundle_root: Path,
    *,
    definition: PipelineDefinition,
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Resolve spec anchors, then the matching cwd HEAD, without refusing an advance.

    Omit the existing stamp when resolving its replacement. Only the code
    commit is stamped.
    """
    stamp: dict[str, str] = {}
    code: str | None = None
    if repo is not None:
        spec_path = bundle_root / anchor.spec_ref(item, definition=definition)
        try:
            spec_text = spec_path.read_text(encoding="utf-8") if spec_path.is_file() else ""
        except (OSError, UnicodeError):
            spec_text = ""
        code, _source = anchor.resolve_anchor(repo, spec_path, spec_text)
        if code is not None:
            resolved = provenance.run_git(repo, "rev-parse", "--verify", "--end-of-options", f"{code}^{{commit}}")
            normalized = (resolved or "").strip().lower()
            code = normalized if is_commit_oid(normalized) else None
        here = cwd or Path.cwd()
        if code is None and provenance.repository_of(here, (repo,)) is not None:
            code = provenance.head_sha(here)
    if code is not None:
        stamp["code"] = code
    return stamp, (() if code is not None else (_NO_CODE_BASELINE,))


def _has_finish_target(layout: WorkspaceLayout, items: Sequence[WorkItem], path: str) -> bool:
    """True when computed placement yields at least one finish target or blocker for the item."""
    plan = resolve_finish_targets(layout, items, path)
    return bool(plan.targets or plan.blockers)


@dataclass(frozen=True, slots=True)
class _Snapshot:
    """The workspace state one `_advance` pass reads."""

    layout: WorkspaceLayout
    definition: PipelineDefinition
    bundle: Bundle
    items: Sequence[WorkItem]
    hold: HoldFact | None
    decision_owner: DecisionOwner | None


@dataclass(frozen=True, slots=True)
class _Resolved:
    """The item, its repository and the finish evidence it was read against."""

    item: WorkItem | None
    old_phase: str | None
    repo: Path | None
    item_repo: ItemRepo | None
    repo_note: str | None
    finish_guard: str | None
    finish_blockers: tuple[str, ...]
    resolved_in: str | None
    """The request's `resolved_in`, or the one a complete finish receipt verified."""


@dataclass(frozen=True, slots=True)
class _Routed:
    """The planned transition and what it stamps."""

    outcome: AdvanceOutcome
    return_plan: returns.ReturnPlan | None
    stamp: dict[str, str]
    drift_warnings: tuple[str, ...]
    baseline_warnings: tuple[str, ...]
    candidate: StageAdvance


@dataclass(frozen=True, slots=True)
class _Gated:
    """What an advance that passed the gate carries into its write."""

    new_phase: str | None
    placement: Placement | None
    completes_execute: bool
    active_return: bool
    returned_coverage: str | None
    bypass: GateBypass | None
    ledger_plan: _decisions.DecisionPlan | None
    owner_ctx: DecisionOwner | None
    warnings: tuple[str, ...]
    receipt: GateEvidence | None
    preview: StageAdvance
    """What a dry run returns in place of composing and publishing."""


@dataclass(frozen=True, slots=True)
class _Composed:
    """One advance rendered into the proposal that writes it."""

    outcome: AdvanceOutcome
    proposal: Proposal
    publication_record: ExecuteReturn | None
    """Set exactly when the proposal publishes through the return journal."""
    result_member: str | None
    repo_note: str | None
    bypass: GateBypass | None
    """Carries `decision_id` once its ledger entry is part of the proposal."""
    warnings: tuple[str, ...]
    """The gate's warnings plus any coverage-unreadable one."""


def _advance(s: _Snapshot, r: AdvanceRequest, before_apply: Callable[[StageAdvance], None] | None) -> StageAdvance:
    resolved = _resolve(s, r)
    routed = _route(s, r, resolved)
    if isinstance(routed, StageAdvance):
        return routed
    if not r.dry_run and before_apply is not None:
        before_apply(routed.candidate)
    gated = _gate(s, r, resolved, routed)
    if isinstance(gated, StageAdvance):
        return gated
    if r.dry_run:
        return gated.preview
    composed = _compose(s, r, resolved, routed, gated)
    return _publish(s, r, routed, gated, composed)


def _resolve(s: _Snapshot, r: AdvanceRequest) -> _Resolved:
    """Read the item, its repository and, completing `finish`, the receipt evidence.

    Raises:
        WorkspaceError: repository selection is invalid.
    """
    layout, bundle, items = s.layout, s.bundle, s.items
    path, resolved_in, cwd = r.path, r.resolved_in, r.cwd
    repo, repo_name, return_ = r.repo, r.repo_name, r.return_
    item = next((candidate for candidate in items if candidate.path == path), None)
    old_phase = item.phase if item is not None else None
    repo_note: str | None = None
    resolved_repo = repo
    item_repo: ItemRepo | None = None
    if resolved_repo is None:
        item_repo = _resolve_repo(layout, items, item, repo_name=repo_name, cwd=cwd)
        resolved_repo, repo_note = item_repo.path, item_repo.note

    finish_guard: str | None = None
    finish_blockers: tuple[str, ...] = ()
    if item is not None and old_phase == "finish" and not return_ and _has_finish_target(layout, items, path):
        finish_guard = finish_read_guard(layout, path, bundle=bundle)
        verification = inspect_finish(layout, path)
        finish_blockers = verification.blockers
        if verification.complete:
            if resolved_in is not None and resolved_in != verification.resolved_in:
                finish_blockers = ("resolved_in does not agree with verified finish receipt",)
            else:
                resolved_in = verification.resolved_in
    return _Resolved(
        item=item,
        old_phase=old_phase,
        repo=resolved_repo,
        item_repo=item_repo,
        repo_note=repo_note,
        finish_guard=finish_guard,
        finish_blockers=finish_blockers,
        resolved_in=resolved_in,
    )


def _route(s: _Snapshot, r: AdvanceRequest, resolved: _Resolved) -> _Routed | StageAdvance:
    """Plan the transition; writes nothing except recovering a pending return publication on a live call.

    A `StageAdvance` is terminal. A routed refusal or a plan with no transition is not: it is a `_Routed` that
    `before_apply` still sees and that leaves through `_gate`.
    """
    layout, definition, bundle, items = s.layout, s.definition, s.bundle, s.items
    path, today, dry_run = r.path, r.today, r.dry_run
    return_, return_scope = r.return_, r.return_scope
    item, old_phase = resolved.item, resolved.old_phase
    resolved_repo, repo_note = resolved.repo, resolved.repo_note
    finish_blockers = resolved.finish_blockers
    stale = stale_spec_for(layout, items, item) if item is not None and not return_ else ()
    by_path = {candidate.path: candidate for candidate in items}
    landed = item is not None and not return_ and bool(descendant_receipt_repos(layout, item, by_path))
    outcome = advance_and_stamp(
        bundle,
        path,
        today=today,
        expected_phase=r.expected_phase,
        effort=r.effort,
        owner=r.owner,
        resolved_in=resolved.resolved_in,
        released_at=r.released_at,
        return_=return_,
        hold=s.hold,
        stale_spec=stale,
        landed_code=landed,
        definition=definition,
        routing_items=routing_items(bundle.root, items, definition=definition),
        dry_run=True,
    )
    if return_scope and not return_:
        return StageAdvance(outcome=_refuse(outcome, "return-scope-invalid", "--return-scope needs --return"))
    pending = returns.pending_return(layout, path) if item is not None else None
    if pending is not None and return_ and item is not None and item.phase == "execute":
        recovered = (
            returns.published(layout, pending, item, scope=return_scope)
            if dry_run
            else returns.recover_publication(layout, pending, scope=return_scope)
        )
        if recovered:
            return StageAdvance(
                outcome=replace(
                    outcome, plan=replace(outcome.plan, refusal=None, changes=(), detail="return already published")
                )
            )
        return StageAdvance(outcome=_refuse(outcome, "return-pending", "pending return publication needs inspection"))
    if pending is not None and not return_:
        return StageAdvance(
            outcome=_refuse(outcome, "return-pending", "pending return needs inspection before advancing")
        )
    return_plan: returns.ReturnPlan | None = None
    if outcome.plan.trigger == "return" and outcome.plan.refusal is None and item is not None:
        if "execute_return" in item.invalid_optional_fields:
            return StageAdvance(outcome=_refuse(outcome, "return-metadata-invalid", "repair malformed execute_return"))
        planned_return = returns.plan_return(
            layout,
            item,
            scope=return_scope,
            definition=definition,
            today=today,
            new_id=lambda: f"ret-{today:%Y%m%d}-{secrets.token_hex(4)}",
        )
        if isinstance(planned_return, tuple):
            return StageAdvance(outcome=_refuse(outcome, *planned_return))
        return_plan = planned_return
    if finish_blockers:
        refused = replace(
            outcome.plan,
            refusal="finish-incomplete",
            route=replace(
                outcome.plan.route,
                blockers=outcome.plan.route.blockers
                + tuple(Blocker("finish-incomplete", message) for message in finish_blockers),
            ),
            changes=(),
            stamp_source=None,
            stamp_baseline=False,
            detail="; ".join(finish_blockers),
            trigger=None,
        )
        outcome = replace(outcome, plan=refused, stamped=None, stamp_title=None, plan_row=False)
    if outcome.plan.refusal is None:
        schema_detail = drift_detail(layout)
        if schema_detail is not None:
            return StageAdvance(outcome=_refuse(outcome, "schema-drift", schema_detail), repo_note=repo_note)
    drift_warnings: tuple[str, ...] = ()
    if (
        item is not None
        and outcome.plan.trigger == "complete"
        and old_phase == "plan"
        and outcome.plan.refusal is None
        and outcome.plan.transition is not None
        and outcome.plan.transition.phase == "execute"
    ):
        drift_warnings = _affects_drift_warnings(bundle.root, item, definition=definition)
    stamp: dict[str, str] = {}
    baseline_warnings: tuple[str, ...] = ()
    if outcome.plan.stamp_baseline and outcome.plan.refusal is None and item is not None:
        stamp, baseline_warnings = _baseline_stamp(
            layout, item, resolved_repo, r.cwd, bundle.root, definition=definition
        )
    candidate = StageAdvance(
        outcome=outcome,
        repo_note=repo_note,
        warnings=drift_warnings + baseline_warnings,
        execute_return=return_plan,
    )
    return _Routed(
        outcome=outcome,
        return_plan=return_plan,
        stamp=stamp,
        drift_warnings=drift_warnings,
        baseline_warnings=baseline_warnings,
        candidate=candidate,
    )


def _gate(s: _Snapshot, r: AdvanceRequest, resolved: _Resolved, routed: _Routed) -> _Gated | StageAdvance:
    """Validate the bypass, run the execute -> finish gate and plan the bypass's ledger entry; writes nothing.

    A `StageAdvance` is terminal: a gate-side refusal, or the routed candidate when nothing is to be applied.
    """
    layout, definition, items, path = s.layout, s.definition, s.items, r.path
    skip_gate, skip_reason, actor = r.skip_gate, r.skip_reason, r.actor
    item, old_phase = resolved.item, resolved.old_phase
    resolved_repo, item_repo, repo_note = resolved.repo, resolved.item_repo, resolved.repo_note
    outcome, candidate = routed.outcome, routed.candidate
    drift_warnings, baseline_warnings = routed.drift_warnings, routed.baseline_warnings
    if skip_gate is not None:
        if not (skip_reason or "").strip() or not (actor or "").strip():
            return replace(
                candidate,
                outcome=_refuse(outcome, "gate-bypass-invalid", "--skip-gate needs a nonempty --reason and --actor"),
            )
        if skip_gate not in COMMIT_GATE_REFUSALS:
            return replace(
                candidate,
                outcome=_refuse(
                    outcome,
                    "gate-bypass-invalid",
                    f"{skip_gate!r} is not a bypassable gate code; one of {sorted(COMMIT_GATE_REFUSALS)}",
                ),
            )
    if outcome.plan.refusal is not None or outcome.plan.transition is None:
        return candidate

    new_phase = outcome.plan.transition.phase or old_phase

    assert item is not None
    warnings: tuple[str, ...] = ()
    bypass: GateBypass | None = None
    gate_receipt: GateEvidence | None = None
    # D-014: the gate belongs to completing the stage that writes code; a path
    # without execute reaches finish ungated.
    completes_execute = old_phase == "execute" and outcome.plan.trigger == "complete" and new_phase != old_phase
    if skip_gate is not None and not completes_execute:
        return replace(
            candidate, outcome=_refuse(outcome, "gate-bypass-unused", "no execute -> finish gate runs on this advance")
        )
    placement = _item_placement(layout, items, item, resolved_repo, item_repo, r.repo_name)
    if completes_execute:
        result = evaluate_gate(
            layout,
            item,
            placement=placement,
            repo=resolved_repo,
            repo_note=repo_note,
            repo_name=item_repo.name if item_repo is not None else _repo_name_of(layout, resolved_repo),
            skip_gate=skip_gate,
            skip_reason=skip_reason,
            actor=actor,
        )
        if result.refusal is not None:
            refused_outcome = _refuse(outcome, result.refusal, result.detail)
            match result.form:
                case "receipt-under-bypass":
                    return StageAdvance(outcome=refused_outcome, repo_note=repo_note, warnings=drift_warnings)
                case "bypass-rejected":
                    return replace(candidate, outcome=refused_outcome)
                case "gate":
                    return StageAdvance(
                        outcome=refused_outcome,
                        repo_note=repo_note,
                        warnings=drift_warnings + baseline_warnings + result.warnings,
                    )
                case None:  # pragma: no cover -- `None` is a pass's form, so a refusal never carries it
                    raise AssertionError("a gate refusal carries a form")
                case _:  # pragma: no cover -- mypy rejects an unhandled `RefusalForm`
                    assert_never(result.form)
        warnings, gate_receipt, bypass = result.warnings, result.receipt, result.bypass
    returned_coverage: str | None = None
    active_return = completes_execute and item.execute_return is not None and item.execute_return.active
    if completes_execute:
        returned_coverage, refusal, detail = returns.verify_completion(layout, item, definition)
        if refusal is not None:
            return replace(candidate, outcome=_refuse(outcome, refusal, detail), gate_receipt=gate_receipt)
    owner_ctx = s.decision_owner
    ledger_plan: _decisions.DecisionPlan | None = None
    if bypass is not None:
        owner_ctx = owner_ctx or decision_context(layout, path).owner
        ledger_plan = _decisions.plan_append(
            owner_ctx.ledger,
            question=f"Bypass the execute -> finish `{bypass.code}` gate for {path}?",
            status="answered",
            answer=f"Bypassed by {bypass.actor}: {bypass.reason}",
            rationale=f"Gate refusal: {bypass.detail}",
            if_wrong=None,
            affects=(path,),
            on=r.today,
            decided_by=bypass.actor,
        )
        if ledger_plan.refusal is not None:
            return replace(
                candidate,
                outcome=_refuse(
                    outcome, "gate-bypass-unrecorded", f"the bypass could not be recorded: {ledger_plan.detail}"
                ),
            )
    return _Gated(
        new_phase=new_phase,
        placement=placement,
        completes_execute=completes_execute,
        active_return=active_return,
        returned_coverage=returned_coverage,
        bypass=bypass,
        ledger_plan=ledger_plan,
        owner_ctx=owner_ctx,
        warnings=warnings,
        receipt=gate_receipt,
        preview=replace(
            candidate, warnings=candidate.warnings + warnings, gate_bypass=bypass, gate_receipt=gate_receipt
        ),
    )


def _compose(s: _Snapshot, r: AdvanceRequest, resolved: _Resolved, routed: _Routed, gated: _Gated) -> _Composed:
    """Render the page, results stub, return coverage and bypass entry into one proposal; writes nothing."""
    layout, definition, bundle = s.layout, s.definition, s.bundle
    path, today = r.path, r.today
    item, old_phase, new_phase = resolved.item, resolved.old_phase, gated.new_phase
    assert item is not None
    outcome, return_plan = routed.outcome, routed.return_plan
    completes_execute, active_return = gated.completes_execute, gated.active_return
    bypass, ledger_plan, owner_ctx, warnings = gated.bypass, gated.ledger_plan, gated.owner_ctx, gated.warnings

    document = (
        parse(bundle.concepts[path].serialize(), path=bundle.root / item_page(path).rel)
        if return_plan is not None
        else load_workspace_bundle(layout, ignore=IGNORE).concepts[path]
    )
    apply_advance(document, outcome.plan)
    if return_plan is not None:
        apply_execute_return(document, return_plan.record)
    if routed.stamp:
        document.set("spec_baseline", routed.stamp)
    if outcome.stamped is not None and outcome.stamp_title is not None:
        upsert(document, outcome.stamped, title=outcome.stamp_title)
        if outcome.plan.sync_plan_table:
            ensure_plan_row(document, outcome.stamped)

    result_member: str | None = None
    result_bytes: bytes | None = None
    facts_root = _facts_root(gated.placement, resolved.repo)
    if (
        outcome.plan.trigger == "complete"
        and facts_root is not None
        and old_phase in RESULTS_PHASES
        and new_phase != old_phase
    ):
        effective_start_sha = _effective_start_sha(
            definition=definition,
            phase=old_phase,
            facts_root=facts_root,
            bundle_root=bundle.root,
            item=item,
            recorded_start=item.start_sha,
        )
        if effective_start_sha is not None:
            facts = provenance.results_facts(
                facts_root,
                phase=old_phase,
                start_sha=effective_start_sha,
                paths=code_affects(item.affects),
                opened=item.opened,
            )
            if facts is not None:
                key = f"{facts.phase}-results"
                ref = artifact_ref(path, MANAGED_ARTIFACTS[key])
                result_member = ref.rel
                result_bytes = render_results(facts).encode("utf-8")
                upsert(document, ref, title=f"{facts.phase.capitalize()} results")

    if completes_execute:
        coverage_ref = stage_artifact_ref(path, definition.artifacts["execute"])
        coverage_path = coverage_ref.path(bundle.root)
        coverage_text: str | None = gated.returned_coverage if active_return else None
        coverage_readable = True
        if coverage_path.exists():
            upsert(document, coverage_ref, title="Execute coverage")
            if not active_return:
                try:
                    coverage_text = coverage_path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    coverage_readable = False
                    warnings = (*warnings, f"finish_obligations: coverage unreadable: {exc}")
        # Advancing accepts caveats; a return leaves the current list intact,
        # then re-advancing replaces only coverage-derived entries.
        if coverage_readable:
            obligation_plan = plan_derive(item, coverage_text, on=today)
            if obligation_plan.changed or KEY in item.invalid_optional_fields:
                before_obligations = document.fm_data(dates="iso").get(KEY, [])
                apply_obligations(document, obligation_plan)
                change = FieldChange(
                    KEY,
                    before_obligations,
                    [entry.to_data() for entry in obligation_plan.after],
                )
                outcome = replace(outcome, plan=replace(outcome.plan, changes=(*outcome.plan.changes, change)))

        if active_return and item.execute_return is not None:
            apply_execute_return(document, replace(item.execute_return, state="completed"))

    page_member = item_page(path).rel
    page_before = (
        bundle.concepts[path].serialize().encode("utf-8")
        if return_plan is not None
        else (bundle.root / page_member).read_bytes()
    )
    writes: list[PlannedWrite] = []
    mkdirs: tuple[str, ...] = ()
    conditions: tuple[DirectoryPrecondition, ...] = ()
    if result_member is not None and result_bytes is not None:
        result_path = bundle.root / result_member
        try:
            result_before = result_path.read_bytes()
        except FileNotFoundError:
            result_before = None
        writes.append(
            PlannedWrite(
                result_member,
                hashlib.sha256(result_before).hexdigest() if result_before is not None else None,
                result_bytes,
            )
        )
        parent = Path(result_member).parent.as_posix()
        mkdirs = (parent,)
        if not (bundle.root / parent).exists():
            conditions = (DirectoryPrecondition(parent, None),)

    if return_plan is not None:
        coverage = returns.coverage_mutation(layout, return_plan)
        writes.extend(coverage.writes)
        mkdirs = (*mkdirs, *coverage.mkdirs)
        conditions = (*conditions, *coverage.directory_preconditions)

    # The bypass entry rides in the same mutation as the phase change: one
    # apply writes both or neither.
    validate_paths: tuple[str, ...] = (path,)
    if bypass is not None and ledger_plan is not None and owner_ctx is not None:
        ledger_member = owner_ctx.ledger.relative_to(bundle.root).as_posix()
        ledger_before = owner_ctx.ledger.read_bytes() if owner_ctx.ledger.exists() else None
        ledger_text = _decisions.render(_decisions.parse(ledger_plan.snapshot.text).preamble, ledger_plan.after)
        writes.append(
            PlannedWrite(
                ledger_member,
                hashlib.sha256(ledger_before).hexdigest() if ledger_before is not None else None,
                ledger_text.encode("utf-8"),
            )
        )
        ledger_parent = Path(ledger_member).parent.as_posix()
        if ledger_parent not in mkdirs:
            mkdirs = (*mkdirs, ledger_parent)
            if not (bundle.root / ledger_parent).exists():
                conditions = (*conditions, DirectoryPrecondition(ledger_parent, None))
        if owner_ctx.owner_path == path:
            upsert(document, _decisions.ledger_ref(path), title="Decisions")
        else:
            owner_member = item_page(owner_ctx.owner_path).rel
            owner_before = (bundle.root / owner_member).read_bytes()
            owner_document = load_workspace_bundle(layout, ignore=IGNORE).concepts[owner_ctx.owner_path]
            upsert(owner_document, _decisions.ledger_ref(owner_ctx.owner_path), title="Decisions")
            writes.append(
                PlannedWrite(
                    owner_member, hashlib.sha256(owner_before).hexdigest(), owner_document.serialize().encode("utf-8")
                )
            )
            validate_paths = (path, owner_ctx.owner_path)
        assert ledger_plan.primary is not None
        bypass = replace(bypass, decision_id=ledger_plan.primary.id)
    writes.insert(
        0, PlannedWrite(page_member, hashlib.sha256(page_before).hexdigest(), document.serialize().encode("utf-8"))
    )
    mutation = WorkMutationPlan(
        root=bundle.root,
        operation="file",
        path_mapping=MappingProxyType({}),
        move_plan=None,
        moves=(),
        writes=tuple(writes),
        deletes=(),
        mkdirs=mkdirs,
        warnings=(),
        refusals=(),
        validate_paths=validate_paths,
        directory_preconditions=conditions,
    )

    transition = outcome.plan.transition
    resolves = transition is not None and transition.work_status == "resolved"
    subject = f"workspace: advance {item_stem(path)} {old_phase or 'none'} -> {new_phase or 'none'}"
    commit_items: tuple[str, ...] = (path,)
    if bypass is not None:
        subject += f" (gate bypass {bypass.code})"
        if owner_ctx is not None and owner_ctx.owner_path != path:
            commit_items = (path, owner_ctx.owner_path)
    workspace_commit = WorkspaceCommit(
        subject + (" (resolved)" if resolves else ""),
        items=() if return_plan is not None else commit_items,
    )

    publication_record: ExecuteReturn | None = None
    if return_plan is not None or active_return:
        publication_record = return_plan.record if return_plan is not None else item.execute_return
        if publication_record is None:
            raise WorkspaceError("return publication has no record; inspect")
    # `bundle` is the lock-held projection, loaded with
    # `IGNORE`, so it satisfies `apply_mutation`'s baseline precondition.
    proposal = Proposal(
        plan=mutation,
        commit=workspace_commit,
        baseline=bundle,
        repo_root=resolved.repo,
        # `None` has the engine read every declared repository; an explicit `repo` resolved none.
        repo_roots=() if r.repo is not None else None,
        validate_read_set=partial(_validate_reads, s, r, resolved, routed, gated),
    )
    return _Composed(
        outcome=outcome,
        proposal=proposal,
        publication_record=publication_record,
        result_member=result_member,
        repo_note=resolved.repo_note,
        bypass=bypass,
        warnings=warnings,
    )


def _validate_reads(s: _Snapshot, r: AdvanceRequest, resolved: _Resolved, routed: _Routed, gated: _Gated) -> None:
    """Recheck, under the apply's lock, the evidence the proposal was composed from.

    Raises:
        WorkspaceError: return metadata or evidence, finish evidence, work schemas or the return plan changed.
    """
    layout, path = s.layout, r.path
    if gated.active_return:
        assert resolved.item is not None
        fresh_items = {i.path: i for i in load_items(load_workspace_bundle(layout, ignore=IGNORE))}
        fresh_item = fresh_items.get(path)
        if fresh_item is None or fresh_item.execute_return != resolved.item.execute_return:
            raise WorkspaceError("execute return metadata changed; inspect and retry")
        text, refusal, detail = returns.verify_completion(layout, fresh_item, s.definition)
        if refusal is not None or text != gated.returned_coverage:
            raise WorkspaceError(detail or "execute return evidence changed; inspect and retry")
    if resolved.finish_guard is not None:
        verified = inspect_finish(layout, path)
        if (
            finish_read_guard(layout, path) != resolved.finish_guard
            or not verified.complete
            or verified.resolved_in != resolved.resolved_in
        ):
            raise WorkspaceError("finish evidence changed; inspect and retry before advancing")
    schema_detail = drift_detail(layout)
    if schema_detail is not None:
        raise WorkspaceError(f"schema-drift: {schema_detail}")
    return_plan = routed.return_plan
    if return_plan is not None and (
        returns.digest(returns.read_member(layout.bundle_dir, return_plan.plan_member)) != return_plan.plan_sha256
    ):
        raise WorkspaceError("return plan changed; inspect and retry")


def _publish(s: _Snapshot, r: AdvanceRequest, routed: _Routed, gated: _Gated, composed: _Composed) -> StageAdvance:
    """Apply the proposal, through the return journal when it carries one, then stamp the active-work pointer."""
    layout, path = s.layout, r.path
    outcome, new_phase = composed.outcome, gated.new_phase
    publish = partial(apply_proposal, layout, composed.proposal)
    if composed.publication_record is not None:
        assert composed.proposal.commit is not None
        application = returns.apply_local_publication(
            layout,
            path,
            composed.publication_record,
            stage_artifact_ref(path, s.definition.artifacts["plan"]).rel,
            composed.proposal.plan,
            composed.proposal.commit,
            publish,
            completion=gated.active_return,
        )
    else:
        application = publish()
    results_path: Path | None = None
    if application.ok:
        outcome = replace(outcome, written=True)
        if composed.result_member is not None:
            results_path = s.bundle.root / composed.result_member

    # Only an entry transition stamps the pointer: it runs at the start of the
    # session it prepares. An exit (`complete`) or `return` runs inside the
    # session it ends, and that session's `SessionEnd` capture must still see
    # the phase it ran -- `gw work touch-active-work` stamps the next session.
    pointer_path: Path | None = None
    if application.ok and outcome.plan.trigger == "dispatch" and new_phase is not None and new_phase != "done":
        pointer_path = provenance.write_active_work(layout, path, new_phase, updated=r.today.isoformat())
    return StageAdvance(
        outcome=outcome,
        results_path=results_path,
        pointer_path=pointer_path,
        repo_note=composed.repo_note,
        application=application,
        warnings=routed.drift_warnings + routed.baseline_warnings + composed.warnings,
        gate_bypass=composed.bypass if application.ok else None,
        gate_receipt=gated.receipt,
        execute_return=routed.return_plan,
    )


def _refuse(outcome: AdvanceOutcome, reason: RefusalReason, detail: str) -> AdvanceOutcome:
    refused = replace(
        outcome.plan, refusal=reason, changes=(), stamp_source=None, stamp_baseline=False, detail=detail, trigger=None
    )
    return replace(outcome, plan=refused, stamped=None, stamp_title=None, plan_row=False)


def _resolve_repo(
    layout: WorkspaceLayout,
    items: Sequence[WorkItem],
    item: WorkItem | None,
    *,
    repo_name: str | None,
    cwd: Path | None,
) -> ItemRepo:
    """The code repo this advance reads.

    The item's own `repo:` (or an ancestor's) wins, then *repo_name*; both are
    `resolve_item_repo`'s. Otherwise the cwd matcher answers: one declared
    repo, or none, is `resolve_repo`'s answer; several are narrowed to the one
    *cwd*'s repository belongs to (`provenance.repository_of` -- a linked
    worktree of it counts). When none does, the repo is `None` with a note:
    the same degrade as a workspace that declares no repo, so inference is
    skipped and the commit gate refuses `no-repo`. The cwd matcher never refuses.
    """

    def by_cwd() -> ItemRepo:
        names = declared_repositories(layout)
        if len(names) > 1:
            here = cwd or Path.cwd()
            match = provenance.repository_of(here, tuple(names.values()))
            if match is not None:
                return ItemRepo(next(name for name, path in names.items() if path == match), match, "cwd")
            return ItemRepo(
                None,
                None,
                "cwd",
                f"{layout.manifest_path}: {len(names)} repositories declared and {here} is in none of them, "
                "so no code repo was resolved",
            )
        path, note = resolve_repo(layout)
        return ItemRepo(next(iter(names), None), path, "sole", note)

    by_path = {candidate.path: candidate for candidate in items}
    return resolve_item_repo(layout, item, by_path, repo_name=repo_name, fallback=by_cwd)


def _affects_drift_warnings(bundle_root: Path, item: WorkItem, *, definition: PipelineDefinition) -> tuple[str, ...]:
    """Advisory plan-file drift, reading a registered source or managed plan artifact.

    The plan-to-execute advance usually registers the source, so its managed
    artifact is the normal fallback. The later commit gate checks actual changes.
    """
    registered = next(
        (
            source.resource
            for source in item.sources
            if source.id == definition.artifacts["plan"].source and source.resource
        ),
        None,
    )
    plan_path = (
        bundle_root / registered.removeprefix("/")
        if registered
        else stage_artifact_ref(item.path, definition.artifacts["plan"]).path(bundle_root)
    )
    try:
        text = plan_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ("affects drift: no plan artifact to read",)
    files = plan_files(text)
    if not files:
        return ("affects drift: no file bullets found in the plan",)
    drift = affects_drift(files, code_affects(item.affects))
    if not drift.uncovered:
        return ()
    return (
        f"affects drift: the plan names {len(drift.uncovered)} path(s) outside `affects`: "
        f"{', '.join(drift.uncovered)}. Suggested widening: {', '.join(drift.widening)}",
    )


def _item_placement(
    layout: WorkspaceLayout,
    items: Sequence[WorkItem],
    item: WorkItem | None,
    repo: Path | None,
    item_repo: ItemRepo | None,
    repo_name: str | None,
) -> Placement | None:
    """The item's computed placement, or `None` when no repository or placement resolves."""
    if item is None or repo is None:
        return None
    name = item_repo.name if item_repo is not None else (repo_name or _repo_name_of(layout, repo))
    try:
        return item_placement(layout, item, {candidate.path: candidate for candidate in items}, repo_name=name)
    except WorkspaceError:
        return None


def _effective_start_sha(
    *,
    definition: PipelineDefinition,
    phase: str | None,
    facts_root: Path,
    bundle_root: Path,
    item: WorkItem,
    recorded_start: str | None,
) -> str | None:
    """The start of the range this stage covers, or `None` for no stub.

    At `execute`, the item's recorded baseline wins, then a derived one. At `finish` nothing else applies:
    the recorded baseline is the *execute* range's start, and a finish stub
    built on it would claim the execute commits.
    """
    if phase != "execute":
        return None
    if recorded_start:
        return recorded_start
    spec_path = bundle_root / anchor.spec_ref(item, definition=definition)
    spec_text = spec_path.read_text(encoding="utf-8") if spec_path.is_file() else ""
    return anchor.phase_start_sha(facts_root, spec_path, spec_text)


def _facts_root(placement: Placement | None, repo: Path | None) -> Path | None:
    """Where the stage's commits landed: the computed worktree when it is a directory.

    A placement whose worktree is missing yields `None` (no stub), never the declared checkout; the repository
    is the root only when no placement resolved at all.
    """
    if placement is not None:
        return placement.worktree if placement.worktree.is_dir() else None
    return repo


__all__ = ["RESULTS_PHASES", "AdvanceRequest", "StageAdvance", "run_stage_advance"]
