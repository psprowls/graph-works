"""Plain-data projections for `gw work` results.

`dataclasses.asdict()` is **not** the public contract (spec 2.6): a core
dataclass gaining a field would silently widen every interface's JSON, and a
core field being renamed would silently break it. One projection per result
family, written out key by key, is what freezes the surface independently of
the internal shapes.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any, Protocol, cast

from gw_kernel.workspace.commits import CommitOutcome
from gw_kernel.workspace.dispatch import DispatchResolution
from gw_kernel.workspace.loadout_dispatch import LoadoutDispatch
from gw_orchestrate.accept_integration import AcceptIntegrationResult
from gw_orchestrate.asks import AskAnswerResult, AskResult
from gw_orchestrate.commands import OrchestrateResult
from gw_orchestrate.dispatch import DispatchFailure, DispatchResult, ObservedPlacement
from gw_orchestrate.gate import GateCheckResult, GateRunResult, GateWaitResult, NotifyResult
from gw_orchestrate.gate_receipts import GateEvidence, UnitEvidence
from gw_orchestrate.integrate import IntegrateResult
from gw_orchestrate.loadout_receipt import LoadoutOutcome
from gw_orchestrate.orca_port import OrcaMessage
from gw_orchestrate.reroute import RerouteResult
from gw_orchestrate.stage_advance import StageAdvance
from gw_orchestrate.wait import WaitResult
from gw_pipeline.finish import FinishTarget
from gw_pipeline.guidance.assembly import Guidance
from gw_pipeline.place import PlaceResult, PruneReport
from gw_pipeline.placement import EffectivePlacement
from gw_work.affecting import WorkAffecting
from gw_work.ahead_behind import AheadBehindRow
from gw_work.archive.commands import ArchiveRun
from gw_work.carried import CarriedContext
from gw_work.commands import (
    ActiveWorkTouch,
    BoardRow,
    ChildRollup,
    Decision,
    DecisionCommandResult,
    DispatchExplanation,
    FilingRun,
    IngestQueueReport,
    ItemRead,
    NextResult,
    OpenDecision,
    OverturnResult,
    PathMutationResult,
    QueueEntry,
    RegenIndexesResult,
    StatusReport,
    Transition,
    WorkItem,
)
from gw_work.ingest_brief import IngestBrief
from gw_work.migrate_placement import MigrationPlan, MigrationResult
from gw_work.obligations import ObligationRecord
from gw_work.path_report import PathReport, PathRuleRef, StageArtifactReport
from gw_work.reconcile import ReconcileContext
from work_tracker_okf.manifest import ManifestNode
from work_tracker_okf.workflow import RouteResult, blocker_messages

from gw_wire.config import rule_payload
from gw_wire.jsonable import commit_payload, jsonable

# ---------------------------------------------------------------------------
# Shared fragments
# ---------------------------------------------------------------------------


def obligation_payload(result: ObligationRecord) -> dict[str, Any]:
    """The `gw work obligation add` contract."""
    plan = result.plan
    application = result.application
    return {
        "path": plan.path,
        "obligations": [entry.to_data() for entry in plan.after],
        "before": [entry.to_data() for entry in plan.before],
        "changed": plan.changed,
        "applied": application is not None,
        "rolled_back": False if application is None else application.rolled_back,
        "failures": [] if application is None else list(application.failures),
        "commit": commit_payload(None if application is None else application.commit),
        "warnings": [] if application is None else list(application.warnings),
        "refusal": None if plan.refusal is None else {"reason": plan.refusal, "detail": plan.detail},
    }


def item_payload(result: ItemRead) -> dict[str, Any]:
    """`/v1/work/item`: one work item read whole."""
    return {
        "path": result.path,
        "frontmatter": jsonable(dict(result.frontmatter)),
        "body": result.body,
        "sources": [{"id": source.id, "resource": source.resource, "title": source.title} for source in result.sources],
        "references": list(result.references),
        "parse_error": result.parse_error,
        "coercion_failures": list(result.coercion_failures),
        "refusal": result.refusal,
        "detail": result.detail,
    }


def _transition(transition: Transition | None) -> dict[str, Any] | None:
    """`Transition` -> the three keys the plugin contract reads, plus its three
    unresolved requests. `None` stays `None`: "this stage completes nothing"
    is a distinguishable answer from "it completes with no changes"."""
    if transition is None:
        return None
    return {
        "phase": transition.phase,
        "work_status": transition.work_status,
        "document_status": transition.document_status,
        "requires": list(transition.requires),
        "sync_plan_table": transition.sync_plan_table,
        "stamp_source": transition.stamp_source,
        "stamp_baseline": transition.stamp_baseline,
    }


def _rollup(rollup: ChildRollup | None) -> dict[str, Any] | None:
    if rollup is None:
        return None
    return {
        "total": rollup.total,
        "terminal": rollup.terminal,
        "open_paths": list(rollup.open_paths),
    }


class _FindingView(Protocol):
    code: str
    severity: str
    message: str
    spec: str
    path: str | None
    line: int | None


class _ReportView(Protocol):
    ok: bool
    findings: tuple[_FindingView, ...]


def _finding(finding: _FindingView) -> dict[str, Any]:
    return {
        "code": finding.code,
        "severity": finding.severity,
        "message": finding.message,
        "spec": finding.spec,
        "path": finding.path,
        "line": finding.line,
    }


def _decision(entry: Decision) -> dict[str, Any]:
    return {
        "id": entry.id,
        "number": entry.number,
        "question": entry.question,
        "status": entry.status,
        "affects": list(entry.affects),
        "decided": entry.decided,
        "supersedes": entry.supersedes,
        "hold": entry.hold,
        "phase": entry.phase,
        "checkpoint": entry.checkpoint,
        "prose": entry.prose,
    }


class _HoldView(Protocol):
    path: str
    owner_path: str
    ledger_path: str
    decision: Decision


def _hold(value: object) -> dict[str, Any]:
    hold = cast(_HoldView, value)
    return {
        "path": hold.path,
        "owner_path": hold.owner_path,
        "ledger_path": hold.ledger_path,
        "decision": _decision(hold.decision),
    }


class _RefusalView(Protocol):
    path: str
    kind: str
    detail: str


class _ApplicationView(Protocol):
    rolled_back: bool
    failures: tuple[str, ...]
    commit: CommitOutcome | None


def _refusal(value: object) -> dict[str, str]:
    refusal = cast(_RefusalView, value)
    return {
        "path": str(refusal.path),
        "kind": str(refusal.kind),
        "detail": str(refusal.detail),
    }


def _application(application: object | None) -> dict[str, Any]:
    viewed = None if application is None else cast(_ApplicationView, application)
    return {
        "applied": viewed is not None,
        "rolled_back": False if viewed is None else viewed.rolled_back,
        "failures": [] if viewed is None else list(viewed.failures),
        "commit": commit_payload(None if viewed is None else viewed.commit),
    }


# ---------------------------------------------------------------------------
# next
# ---------------------------------------------------------------------------


def normalized_payload(result: NextResult) -> list[dict[str, str]] | None:
    """Persisted managed-source repairs, each identified by canonical path.

    Keyed off `application.normalized` -- what actually persisted -- not off
    `normalizations`, which is the plan. A dry-run preview reports nothing
    normalized because nothing was.
    """
    persisted = set(result.application.normalized)
    if not persisted:
        return None
    payload: list[dict[str, str]] = []
    for change in result.normalizations:
        if change.path not in persisted:
            continue
        payload.append(
            {
                "path": change.path,
                "source_id": str(change.ref.source_id),
                "resource": change.ref.resource,
            }
        )
    return payload or None


def descent_payload(result: NextResult) -> dict[str, Any] | None:
    if result.descent is None:
        return None
    return {
        "from": result.requested_path,
        "path": list(result.descent.path),
        "leaf": result.descent.leaf,
        "blocked_at": result.descent.blocked_at,
        "reason": result.descent.reason,
    }


def _dispatch_loadout(outcome: LoadoutOutcome | None) -> dict[str, Any] | None:
    """`applied` or `unconfirmed` with its detail and warnings; `None` for a dispatch with no loadout."""
    if outcome is None:
        return None
    return {"outcome": outcome.outcome, "detail": outcome.detail, "warnings": list(outcome.warnings)}


def dispatch_payload(resolution: DispatchResolution | DispatchResult) -> dict[str, Any]:
    """Project either the existing dispatch profile or a worker dispatch result.

    The profile form predates the worker verb and remains a public contract.
    """
    if isinstance(resolution, DispatchResult):
        placement = resolution.placement
        return {
            "ok": resolution.ok,
            "status": resolution.status,
            "key": resolution.key,
            "task_id": resolution.task_id,
            "task_title": resolution.task_title,
            "display_name": resolution.display_name,
            "dispatch_id": resolution.dispatch_id,
            "run_id": resolution.run_id,
            "terminal": resolution.terminal,
            "placement": None if placement is None else _observed_placement(placement),
            "recorded": resolution.recorded,
            "probe": resolution.probe,
            "delivery": resolution.delivery,
            "loadout": _dispatch_loadout(resolution.loadout),
            "record_path": resolution.record_path,
            "failure": _dispatch_failure(resolution.failure),
        }
    profile = resolution.profile
    return {
        "profile": {
            "skill": profile.skill,
            "mode": profile.mode,
            "prompt_tail": profile.prompt_tail,
            "agent": profile.agent,
            "model": profile.model,
            "reasoning_effort": profile.reasoning_effort,
            # Present only while a rule's loadout is in force, so a workspace without one projects as before.
            **({} if profile.loadout is None else {"loadout": profile.loadout.name}),
        },
        "provenance": {
            field: {
                "rule": {"source": origin.rule.source, "index": origin.rule.index, "name": origin.rule.name},
                "reason": origin.reason,
                **({} if origin.loadout is None else {"loadout": origin.loadout}),
            }
            for field, origin in resolution.provenance.items()
        },
    }


def _observed_placement(placement: ObservedPlacement) -> dict[str, Any]:
    return {
        "path": placement.path,
        "branch": placement.branch,
        "display_name": placement.display_name,
        "notes": list(placement.notes),
        "start_sha": placement.start_sha,
    }


def _dispatch_failure(failure: DispatchFailure | None) -> dict[str, Any] | None:
    if failure is None:
        return None
    return {
        "step": failure.step,
        "reason": failure.reason,
        "detail": failure.detail,
        "task_id": failure.task_id,
        "dispatch_id": failure.dispatch_id,
        "refusal": failure.refusal,
    }


def reroute_payload(result: RerouteResult) -> dict[str, Any]:
    """Project a worker reroute result without exposing internal record data."""
    overrides = result.overrides
    return {
        "ok": result.ok,
        "status": result.status,
        "key": result.key,
        "run_id": result.run_id,
        "reason": result.reason,
        "superseded_task_id": result.superseded_task_id,
        "superseded_dispatch_id": result.superseded_dispatch_id,
        "overrides": None
        if overrides is None
        else {
            "agent": overrides.agent,
            "model": overrides.model,
            "effort": overrides.effort,
        },
        "record_path": result.record_path,
        "failure": _dispatch_failure(result.failure),
    }


def _wait_message(message: OrcaMessage) -> dict[str, Any]:
    payload = message["payload"]
    return {
        "id": message["id"],
        "type": message["type"],
        "subject": message["subject"],
        "body": message["body"],
        "from": message["from_"],
        "created_at": message["created_at"],
        "payload": dict(payload) if payload is not None else message["payload_raw"],
    }


def wait_payload(result: WaitResult) -> dict[str, Any]:
    """Project one coordinator wait, including its reserved nullable slots."""
    return {
        "status": result.status,
        "run_id": result.run_id,
        "delivery_id": result.delivery_id,
        "messages": [_wait_message(message) for message in result.messages],
        "absorbed": [
            {"message_id": item.message_id, "type": item.type, "dispatch_id": item.dispatch_id, "reason": item.reason}
            for item in result.absorbed
        ],
        "self_acked": result.self_acked,
        "rebound": result.rebound,
        "sleep_gap": None if result.sleep_gap_s is None else {"seconds": result.sleep_gap_s},
        "waited_s": result.waited_s,
        "pending_questions": (
            None if result.pending_questions is None else [dict(q) for q in result.pending_questions]
        ),
        "warnings": list(result.warnings),
        "liveness": result.liveness,
    }


def next_blockers(result: NextResult) -> list[str]:
    """The route's blockers, plus the descent's own refusal and the dispatch
    preflight refusal when either exists.

    A `--descend` that could not reach a leaf is a fact `route()` never sees:
    routing ran against the ancestor, so its blockers explain the ancestor and
    say nothing about why the walk stopped. The `--descend:` prefix is the
    marker the workflow skill matches on.

    Configuration preflight is the same shape of thing one layer further out:
    `work-tracker-okf` declines the skill mapping by name, so `RouteResult`
    cannot know a configured skill is malformed. It is appended here for the
    same reason the descent refusal is -- a stop condition the routing table
    cannot see, surfaced through the channel the workflow skill already reads.
    """
    blockers = list(blocker_messages(result.route))
    descent = result.descent
    if descent is not None and descent.leaf is None and descent.reason:
        blockers.append(f"--descend: {descent.reason}")
    if result.dispatch_preflight is not None:
        blockers.append(result.dispatch_preflight)
    return blockers


def next_blocker_kinds(result: NextResult) -> list[str]:
    """Kinds parallel to the route, descent and preflight blocker messages."""
    kinds: list[str] = [blocker.kind for blocker in result.route.blockers]
    descent = result.descent
    if descent is not None and descent.leaf is None and descent.reason:
        kinds.append("descend")
    if result.dispatch_preflight is not None:
        kinds.append("dispatch-preflight")
    return kinds


def _path_candidates(route: RouteResult) -> list[dict[str, Any]]:
    return [
        {
            "stages": list(candidate.stages),
            "rule": {"source": candidate.rule.source, "index": candidate.rule.index, "name": candidate.rule.name},
            "assignment": dict(candidate.assignment),
        }
        for candidate in route.path_candidates
    ]


def _usable_resolution(result: NextResult) -> DispatchResolution | None:
    """The resolution `next_payload` and `work_queue_payload` may show.

    `None` when there is no dispatch, or when a preflight refused the profile
    the fold produced -- the route still has a dispatch, but the skill it
    names is unusable. One rule, so both projections agree by construction.
    """
    resolution = result.dispatch_resolution
    return None if resolution is None or result.dispatch_preflight is not None else resolution


def _usable_on_dispatch(result: NextResult) -> Transition | None:
    """The `on_dispatch` transition `next_payload` and `work_queue_payload` may show.

    `None` when a preflight refused the dispatch fold's profile -- the same
    condition `_usable_resolution` gates on, kept as its own helper because
    `on_dispatch` is `None`-able independently of whether a resolution exists.
    """
    return None if result.dispatch_preflight is not None else result.route.on_dispatch


def _finish_target(target: FinishTarget) -> dict[str, Any]:
    return {
        "repo": {
            "name": target.repo.name,
            "path": str(target.repo.path) if target.repo.path else None,
            "source": target.repo.source,
        },
        "worktree": target.worktree,
        "source_branch": target.source_branch,
        "target_branch": target.target_branch,
        "target_worktree": target.target_worktree,
        "default_strategy": target.default_strategy,
    }


def _guidance_entries(guidance: Guidance | None) -> list[dict[str, Any]]:
    """Admitted entries without their text -- the file is where the text lives."""
    if guidance is None:
        return []
    return [
        {"path": e.path, "id": e.id, "kind": e.kind, "why": e.why, "tokens": e.tokens, "score": e.score}
        for e in guidance.entries
    ]


def _carried_context(frame: CarriedContext) -> dict[str, Any]:
    """Slots keyed by name in registry order; `data` copied to a plain dict (a
    producer keeps it `json.dumps`-able). Always the full shape, never `None`."""
    return {
        "slots": {
            slot.name: {
                "title": slot.title,
                "lines": list(slot.fill.lines),
                "data": dict(slot.fill.data),
                "warnings": list(slot.fill.warnings),
            }
            for slot in frame.slots
        },
        "warnings": list(frame.warnings),
    }


def _path_rule(rule: PathRuleRef) -> dict[str, Any]:
    return {"name": rule.name, "source": rule.source, "index": rule.index}


def _path(report: PathReport | None) -> dict[str, Any] | None:
    if report is None:
        return None
    return {
        "stages": None if report.stages is None else list(report.stages),
        "current": report.current,
        "next": report.next,
        "rule": None if report.rule is None else _path_rule(report.rule),
        "candidates": [{"stages": list(c.stages), "rule": _path_rule(c.rule)} for c in report.candidates],
    }


def _artifacts(reports: Sequence[StageArtifactReport]) -> dict[str, Any]:
    return {
        a.stage: {
            "file": a.file,
            "source": a.source,
            "required": a.required,
            "on_path": a.on_path,
            "path": str(a.path),
            "exists": a.exists,
        }
        for a in reports
    }


def next_payload(result: NextResult, *, bundle_root: Path) -> dict[str, Any]:
    """The `gw work next` contract: phase, status, blockers, on_complete,
    action, normalized, child_rollup -- plus the donor-compatible additions
    `gw next` (C6) wraps.

    A non-null *preflight* nulls `action` and `on_dispatch`: the route still
    has a dispatch, but the skill it names is unusable, and a caller reading
    either key must not be handed a name or a transition for a dispatch that
    can never happen.

    `path` / `artifacts` are always present; `null` / `{}` when nothing will run.
    `guidance` / `guidance_warnings` / `guidance_file` / `guidance_judged` /
    `guidance_reused` are always present; empty/`null` unless the caller
    requested assembly (only the CLI does). `guidance_judged` and
    `guidance_reused` are `null` whenever selection did not run.
    `repository_notes` is always present; empty unless the selected item's
    managed repository is behind its track.
    `carried_context` is always present: `{"slots": {}, "warnings": []}` unless
    a usable dispatch's stage has applicable slots (ledger D-002/D-004).
    """
    resolution = _usable_resolution(result)
    return {
        "finish_targets": [_finish_target(t) for t in result.finish_targets],
        "requested_path": result.requested_path,
        "selected_path": result.selected_path,
        "work_status": result.state.work_status,
        "kind": result.state.type,
        "phase": result.state.phase,
        "effort": result.state.effort,
        "action": None if resolution is None else {"skill": resolution.profile.skill, "reason": result.route.reason},
        "artifact": None if result.artifact is None else {"path": str(result.artifact.path(bundle_root))},
        "path": _path(result.path),
        "artifacts": _artifacts(result.artifacts),
        "on_dispatch": _transition(_usable_on_dispatch(result)),
        "on_complete": _transition(result.route.on_complete),
        "path_candidates": _path_candidates(result.route),
        "blockers": next_blockers(result),
        "blocker_kinds": next_blocker_kinds(result),
        "dispatch": None if resolution is None else dispatch_payload(resolution),
        "child_rollup": _rollup(result.child_rollup),
        "descent": descent_payload(result),
        "normalized": normalized_payload(result),
        "commits": [commit_payload(commit) for commit in result.application.commits],
        "guidance": _guidance_entries(result.guidance),
        "guidance_warnings": [] if result.guidance is None else list(result.guidance.warnings),
        "guidance_file": None if result.guidance_file is None else str(result.guidance_file),
        "guidance_judged": None if result.guidance is None else result.guidance.judged,
        "guidance_reused": None if result.guidance is None else result.guidance.reused,
        "repository_notes": list(result.repository_notes),
        "carried_context": _carried_context(result.carried),
        # Present only while a loadout is in force, so a workspace without one projects as before.
        **({} if result.loadout is None else {"loadout": _loadout_dispatch(result.loadout)}),
    }


def dispatch_explain_payload(explanation: DispatchExplanation) -> dict[str, Any]:
    """`/v1/dispatch/explain`: the attributes, every rule with whether it
    matched, and the profile -- through `dispatch_payload` and
    `next_blockers`, so profile, provenance and blockers equal `/v1/work/next`'s."""
    resolution = explanation.resolution
    dispatch = None if resolution is None else dispatch_payload(resolution)
    return {
        "path": explanation.path,
        "attributes": None if explanation.attributes is None else dict(explanation.attributes),
        "packaged_rules": None
        if explanation.packaged_rules is None
        else [rule_payload(r) for r in explanation.packaged_rules],
        "rules": [{**rule_payload(rule), "matched": matched} for rule, matched in explanation.rules],
        "profile": None if dispatch is None else dispatch["profile"],
        "provenance": None if dispatch is None else dispatch["provenance"],
        "blockers": next_blockers(explanation.next_result),
    }


def work_queue_payload(entries: Sequence[QueueEntry]) -> dict[str, Any]:
    """`/v1/work/queue`: one row per active item, by `next_payload`'s rules.

    `skill`/`mode`/`reason` come from `_usable_resolution` and `requires` from
    `_usable_on_dispatch`, both nulled by a preflight exactly as `next_payload`
    nulls `action` and `on_dispatch` -- so the queue and `/v1/work/next` agree
    by construction. `blockers` is `next_blockers`.
    """
    rows: list[dict[str, Any]] = []
    for entry in entries:
        result = entry.result
        resolution = _usable_resolution(result)
        on_dispatch = _usable_on_dispatch(result)
        rows.append(
            {
                "path": result.selected_path,
                "type": result.state.type,
                "title": entry.item.title,
                "phase": result.state.phase,
                "work_status": result.state.work_status,
                "skill": None if resolution is None else resolution.profile.skill,
                "mode": None if resolution is None else resolution.profile.mode,
                "reason": None if resolution is None else result.route.reason,
                "blockers": next_blockers(result),
                "blocker_kinds": next_blocker_kinds(result),
                "requires": [] if on_dispatch is None else list(on_dispatch.requires),
            }
        )
    return {"items": rows}


# ---------------------------------------------------------------------------
# advance
# ---------------------------------------------------------------------------


def _json_safe(value: object) -> object:
    """`FieldChange.before`/`after` mirror whatever type the field is written
    as -- `updated` is a raw `date` (advance.py writes it bare so ruamel does
    not requote it); every other field is already a JSON-native string."""
    return value.isoformat() if isinstance(value, date) else value


def advance_payload(result: StageAdvance, path: str) -> dict[str, Any]:
    """The `gw work advance` contract: phase, status, blockers, on_complete."""
    plan = result.outcome.plan
    applied = {change.key: [_json_safe(change.before), _json_safe(change.after)] for change in plan.changes}
    stamped: dict[str, str] = {}
    if result.outcome.stamped is not None:
        assert result.outcome.stamped.source_id is not None
        stamped[result.outcome.stamped.source_id] = result.outcome.stamped.resource
    phase = plan.transition.phase if plan.transition is not None else None
    status = plan.transition.work_status if plan.transition is not None else None
    application = result.application
    return {
        "path": path,
        "phase": phase,
        "work_status": status,
        "blockers": list(blocker_messages(plan.route)),
        "blocker_kinds": [b.kind for b in plan.route.blockers],
        "on_complete": _transition(plan.route.on_complete),
        "changes": applied,
        "stamped": stamped,
        "plan_row": result.outcome.plan_row,
        "changed": result.outcome.changed,
        "applied": application is not None,
        "rolled_back": False if application is None else application.rolled_back,
        "failures": [] if application is None else list(application.failures),
        "commit": commit_payload(None if application is None else application.commit),
        "warnings": list(result.warnings) + ([] if application is None else list(application.warnings)),
        "refusal": None if plan.refusal is None else {"reason": plan.refusal, "detail": plan.detail},
        "results_path": None if result.results_path is None else str(result.results_path),
        "pointer_path": None if result.pointer_path is None else str(result.pointer_path),
        "repo_note": result.repo_note,
        "gate_bypass": None
        if result.gate_bypass is None
        else {
            "code": result.gate_bypass.code,
            "reason": result.gate_bypass.reason,
            "actor": result.gate_bypass.actor,
            "detail": result.gate_bypass.detail,
            "decision_id": result.gate_bypass.decision_id,
        },
        "gate_receipt": _gate_match(result.gate_receipt),
    }


def _gate_match(match: GateEvidence | None) -> dict[str, Any] | None:
    if match is None:
        return None
    return {
        "owner": match.owner,
        "run_id": match.run_id,
        "units": [{"name": unit.name, "owner": unit.owner, "run_id": unit.run_id} for unit in match.units],
    }


def _reuse(evidence: UnitEvidence | None) -> dict[str, str] | None:
    return None if evidence is None else {"owner": evidence.owner, "run_id": evidence.run_id}


def _gate_refusal(refusal: str | None, detail: str) -> dict[str, str] | None:
    return None if refusal is None else {"reason": refusal, "detail": detail}


def _gate_notify(notify: NotifyResult | None) -> dict[str, Any] | None:
    if notify is None:
        return None
    return {"registered": notify.registered, "terminal": notify.terminal, "reason": notify.reason}


def gate_run_payload(result: GateRunResult, path: str) -> dict[str, Any]:
    """The `gw work gate run` contract."""
    return {
        "path": path,
        "status": result.status,
        "position": result.position,
        "run_id": result.run_id,
        "command": result.command,
        "names": list(result.names),
        "units": [
            {"name": unit.name, "planned": unit.planned, "reused_from": _reuse(unit.reused_from)}
            for unit in result.units
        ],
        "stale": list(result.stale),
        "log_path": result.log_path,
        "match": _gate_match(result.match),
        "warnings": list(result.warnings),
        "notify": _gate_notify(result.notify),
        "refusal": _gate_refusal(result.refusal, result.detail),
    }


def gate_wait_payload(result: GateWaitResult, path: str, *, warnings: Sequence[str] = ()) -> dict[str, Any]:
    """The `gw work gate wait` contract; `warnings` carries the interface's own notes (the wait floor)."""
    return {
        "path": path,
        "status": result.status,
        "position": result.position,
        "run_id": result.run_id,
        "exit": result.exit,
        "recorded": result.recorded,
        "log_path": result.log_path,
        "log_tail": result.log_tail,
        "receipt_path": result.receipt_path,
        "units": [{"name": name, "exit": exit_value} for name, exit_value in result.units],
        "repo_wide_exit": result.repo_wide_exit,
        "tree_changed": result.tree_changed,
        "warnings": list(warnings),
        "refusal": _gate_refusal(result.refusal, result.detail),
    }


def gate_check_payload(result: GateCheckResult, path: str) -> dict[str, Any]:
    """The `gw work gate check` contract; `reason` is the unsatisfied detail."""
    return {
        "path": path,
        "status": result.status,
        "reason": result.detail if result.status == "unsatisfied" else None,
        "tree": result.tree,
        "stale": list(result.stale),
        "match": _gate_match(result.match),
        "warnings": list(result.warnings),
        "refusal": _gate_refusal(result.refusal, result.detail),
    }


# ---------------------------------------------------------------------------
# touch-active-work
# ---------------------------------------------------------------------------


def touch_active_work_payload(result: ActiveWorkTouch) -> dict[str, Any]:
    return {
        "path": result.path,
        "phase": result.phase,
        "pointer_path": None if result.pointer_path is None else str(result.pointer_path),
        "refusal": None if result.refusal is None else {"reason": result.refusal, "detail": result.detail},
    }


# ---------------------------------------------------------------------------
# file
# ---------------------------------------------------------------------------


def file_payload(outcome: FilingRun) -> dict[str, Any]:
    plan = outcome.plan
    application = outcome.application
    return {
        "path": plan.filing.path,
        "page_path": str(plan.filing.target),
        "refusal": plan.refusal,
        "detail": plan.filing.detail,
        "logged": None if plan.log is None else plan.log.entry,
        "warnings": [*plan.warnings, *(() if application is None else application.warnings)],
        "applied": application is not None and application.ok and bool(application.written),
        "rolled_back": False if application is None else application.rolled_back,
        "failures": [] if application is None else list(application.failures),
        "commit": commit_payload(None if application is None else application.commit),
    }


# ---------------------------------------------------------------------------
# status / lint / regen-index
# ---------------------------------------------------------------------------


def status_payload(report: StatusReport) -> dict[str, Any]:
    resume = report.resume
    return {
        "total": report.rollup.total,
        "by_work_status": dict(report.rollup.by_work_status),
        "by_type": dict(report.rollup.by_type),
        "by_phase": dict(report.rollup.by_phase),
        "not_started": report.rollup.not_started,
        "children": {path: _rollup(rolled) for path, rolled in report.rollup.children.items()},
        "resume": None
        if resume is None
        else {
            "primary": {"path": resume.primary.path, "title": resume.primary.title},
            "alternatives": [{"path": item.path, "title": item.title} for item in resume.alternatives],
        },
    }


def _work_row(item: WorkItem) -> dict[str, Any]:
    return {
        "path": item.path,
        "type": item.type,
        "title": item.title,
        "work_status": item.work_status,
        "phase": item.phase,
        "effort": item.effort,
        "owner": item.owner,
        "parent": item.parent_path,
        "updated": item.updated,
    }


def _placement_payload(placement: EffectivePlacement | None) -> dict[str, Any] | None:
    if placement is None:
        return None
    return {
        "repo": placement.repo_name,
        "branch": placement.branch,
        "worktree": placement.worktree,
        "source": placement.source,
    }


def work_list_payload(rows: Sequence[BoardRow]) -> dict[str, Any]:
    """`/v1/work/list`: the board's rows. `parent` is the parent item's canonical path or null; `placement` is
    the item's effective placement or null."""
    return {"items": [{**_work_row(row.item), "placement": _placement_payload(row.placement)} for row in rows]}


def work_affecting_payload(result: WorkAffecting) -> dict[str, Any]:
    """`/v1/work/affecting`: the board rows whose `affects` meet a path, each carrying only its matching entries."""
    return {
        "repo": result.repo,
        "path": result.path,
        "items": [
            {
                **_work_row(row.item),
                "affects": list(row.matching),
                "placement": _placement_payload(row.placement),
            }
            for row in result.rows
        ],
        "refusal": result.refusal,
    }


def work_ahead_behind_payload(rows: Sequence[AheadBehindRow]) -> dict[str, Any]:
    """`/v1/work/ahead-behind`: each placed item's branch, merge target and live ahead/behind counts."""
    return {
        "items": [
            {
                "path": row.path,
                "repo": row.repo,
                "branch": row.branch,
                "merge_target": row.merge_target,
                "ahead": row.ahead,
                "behind": row.behind,
                "status": row.status,
            }
            for row in rows
        ]
    }


def _manifest_node(node: ManifestNode) -> dict[str, Any]:
    return {
        "path": node.path,
        "page": node.page,
        "type": node.type,
        "title": node.title,
        "work_status": node.work_status,
        "phase": node.phase,
        "archived": node.archived,
        "artifacts": [
            {"source_id": artifact.source_id, "resource": artifact.ref.resource} for artifact in node.artifacts
        ],
        "children": [_manifest_node(child) for child in node.children],
    }


def ingest_brief_payload(brief: IngestBrief) -> dict[str, Any]:
    """A whole-item ingest brief; `suggested_summary_path` and `merge_mode` match `DocumentBrief`'s names."""
    return {
        "requested": brief.requested,
        "path": brief.path,
        "root": brief.root,
        "refusal": brief.refusal,
        "detail": brief.detail,
        "open_paths": list(brief.open_paths),
        "origin": brief.origin,
        "existing_source": brief.existing_source,
        "merge_mode": brief.existing_source is not None,
        "suggested_summary_path": brief.suggested_summary_path,
        "word_counts": dict(brief.word_counts),
        "manifest": None if brief.manifest is None else _manifest_node(brief.manifest),
    }


def ingest_queue_payload(report: IngestQueueReport) -> dict[str, Any]:
    return {
        "pending": [
            {
                "path": entry.path,
                "work_status": entry.work_status,
                "resource": entry.resource,
                "origin": entry.origin,
                "refusal": entry.refusal,
            }
            for entry in report.pending
        ]
    }


def lint_payload(report: object) -> dict[str, Any]:
    view = cast(_ReportView, report)
    return {"ok": view.ok, "findings": [_finding(finding) for finding in view.findings]}


def regen_index_payload(result: RegenIndexesResult) -> dict[str, Any]:
    application = result.application
    return {
        "indexes": [str(plan.path) for plan in (*result.plans, *result.marker_strips) if plan.changed],
        "warnings": [*result.mutation.warnings, *(() if application is None else application.warnings)],
        "refusals": [_refusal(item) for item in result.mutation.refusals],
        "applied": application is not None,
        "rolled_back": False if application is None else application.rolled_back,
        "failures": [] if application is None else list(application.failures),
        "commit": commit_payload(None if application is None else application.commit),
    }


# ---------------------------------------------------------------------------
# archive
# ---------------------------------------------------------------------------


def _wiki_archive(run: ArchiveRun) -> dict[str, Any]:
    plan = run.wiki_plan
    wiki = run.wiki
    return {
        "tokens": list(plan.tokens),
        "path_mapping": {move.source: move.dest for move in plan.moves.moves},
        "skipped": [
            {"token": skipped.token, "reason": skipped.reason, "detail": skipped.detail} for skipped in plan.skipped
        ],
        "refusals": [_refusal(refusal) for refusal in (*plan.moves.refusals, *(() if wiki is None else wiki.refusals))],
        "archived": [] if wiki is None else list(wiki.archived),
        "indexes": [] if wiki is None else [str(update.path) for update in wiki.indexes if update.changed],
        "failures": []
        if wiki is None
        else [f"{failure.path}: {failure.kind} -- {failure.error}" for failure in wiki.move.failed],
    }


def _prune_payload(pruned: PruneReport | None) -> dict[str, Any] | None:
    if pruned is None:
        return None
    return {
        "removed_worktrees": list(pruned.removed_worktrees),
        "deleted_branches": list(pruned.deleted_branches),
        "kept": [
            {"path": kept.path, "repo": kept.repo, "branch": kept.branch, "why": kept.why} for kept in pruned.kept
        ],
    }


def archive_payload(run: ArchiveRun, *, dry_run: bool) -> dict[str, Any]:
    result = run.result
    return {
        "dry_run": dry_run,
        "ok": run.ok,
        "conflict": list(run.conflict),
        "path_mapping": dict(run.plan.path_mapping),
        "indexes": [] if result is None else [path for path in result.written if path.endswith("index.md")],
        "warnings": [*run.plan.warnings, *(() if result is None else result.warnings), *run.prune_warnings],
        "refusals": [_refusal(refusal) for refusal in run.plan.refusals],
        **_application(result),
        "pruned": _prune_payload(run.pruned),
        "wiki_commit": commit_payload(run.wiki_commit),
        "pointer_cleared": run.pointer_cleared,
        "logged": run.logged,
        "wiki": _wiki_archive(run),
    }


def path_mutation_payload(result: PathMutationResult, *, sources: Sequence[str] | None = None) -> dict[str, Any]:
    return {
        "path_mapping": dict(result.plan.path_mapping),
        **({"sources": list(sources)} if sources is not None and len(sources) > 1 else {}),
        "indexes": [write.member for write in result.plan.writes if write.member.endswith("index.md")],
        "warnings": [*result.plan.warnings, *(() if result.application is None else result.application.warnings)],
        "refusals": [_refusal(refusal) for refusal in result.plan.refusals],
        **_application(result.application),
    }


# ---------------------------------------------------------------------------
# decisions
# ---------------------------------------------------------------------------


def decision_payload(result: DecisionCommandResult) -> dict[str, Any]:
    plan = result.plan
    application = result.application
    return {
        "owner_path": result.owner.owner_path,
        "requested_path": result.owner.redirected_from or result.owner.owner_path,
        "ledger_path": str(result.owner.ledger),
        "entry": None if plan is None or plan.primary is None else _decision(plan.primary),
        "superseded": None if plan is None or plan.superseded is None else plan.superseded.id,
        "refusal": None if plan is None else plan.refusal,
        **_application(application),
        "entries": [_decision(entry) for entry in result.entries],
        "counts": dict(result.counts),
        "warnings": list(result.warnings),
    }


def open_decisions_payload(records: Sequence[OpenDecision]) -> dict[str, Any]:
    """`/v1/work/decisions/open`: every open entry across active owners, with the items it holds."""
    return {
        "decisions": [
            {
                "owner_path": record.owner_path,
                "ledger_path": str(record.ledger),
                "held": list(record.held),
                "entry": _decision(record.decision),
            }
            for record in records
        ]
    }


def overturn_payload(result: OverturnResult) -> dict[str, Any]:
    decision = result.plan.decision
    filing = result.plan.filing
    application = None if result.application is None else result.application.mutation
    return {
        "owner_path": result.owner.owner_path,
        "requested_path": result.owner.redirected_from or result.owner.owner_path,
        "ledger_path": str(result.owner.ledger),
        "entry": None if decision.primary is None else _decision(decision.primary),
        "superseded": None if decision.superseded is None else decision.superseded.id,
        "refusal": result.plan.refusal,
        **_application(application),
        "follow_up": {"path": filing.filing.path, "page_path": str(filing.filing.target)},
        "follow_up_filed": application is not None and application.ok,
        "warnings": list(result.warnings),
    }


def _ask_file(path: Path | None, resource: str | None) -> dict[str, Any] | None:
    return None if path is None else {"path": str(path), "resource": resource}


def ask_payload(result: AskResult) -> dict[str, Any]:
    """`gw work ask --json`: where the payload is, and what Orca carries."""
    return {
        "ok": result.ok,
        "applied": result.applied,
        "payload": _ask_file(result.payload_path, result.resource),
        "orca": None
        if result.orca_question is None
        else {"question": result.orca_question, "options": result.orca_options},
        "refusals": list(result.refusals),
    }


def ask_answer_payload(result: AskAnswerResult) -> dict[str, Any]:
    """`gw work ask-answer --json`: the recorded answer's reply body."""
    return {
        "ok": result.ok,
        "applied": result.applied,
        "changed": result.changed,
        "payload": _ask_file(result.payload_path, result.resource),
        "reply_body": result.reply_body,
        "refusals": list(result.refusals),
    }


# ---------------------------------------------------------------------------
# orchestrate
# ---------------------------------------------------------------------------


def _placement(value: object | None) -> dict[str, Any] | None:
    """Project a computed code placement, or null for a workspace-repository dispatch."""
    if value is None:
        return None
    placement = cast(Any, value)
    return {
        "repo": {"name": placement.repo_name, "path": str(placement.repo_root)},
        "branch": placement.branch,
        "worktree": str(placement.worktree),
        "parent_branch": placement.parent_branch,
        "parent_worktree": str(placement.parent_worktree),
        "owner_path": placement.owner_path,
        "slug": placement.slug,
    }


def _checkpoints(value: object | None) -> dict[str, Any] | None:
    """Project a checkpoint reading, or null when a dispatch has none."""
    if value is None:
        return None
    view = cast(Any, value)
    return {"status": view.status, "items": list(view.items)}


def _loadout_dispatch(decision: LoadoutDispatch | None) -> dict[str, Any] | None:
    """Project a dispatch's loadout decision, or null for a dispatch with no loadout. Never an `env` value."""
    if decision is None:
        return None
    return {
        "name": decision.name,
        "content_hash": decision.content_hash,
        "dropped": list(decision.dropped),
        "warnings": list(decision.warnings),
    }


def orchestrate_payload(result: OrchestrateResult) -> dict[str, Any]:
    return {
        "path": result.path,
        "terminal": result.terminal,
        "max_parallel": result.max_parallel,
        "slots_free": result.slots_free,
        "max_attend": result.max_attend,
        "attend_slots_free": result.attend_slots_free,
        "supervise_merges": result.supervise_merges,
        "live": list(result.live),
        "live_finishes": [
            {
                "key": finish.key,
                "path": finish.path,
                "merge_target": finish.merge_target,
                "auto_merge": finish.auto_merge,
                "finish_targets": [_finish_target(t) for t in finish.finish_targets],
            }
            for finish in result.live_finishes
        ],
        "repo": None
        if result.code_repo is None
        else {"name": result.code_repo_name, "path": result.code_repo, "source": result.code_repo_source},
        "dispatches": [
            {
                "repo": {
                    "name": result.dispatch_repos[dispatch.key].name,
                    "path": str(result.dispatch_repos[dispatch.key].path)
                    if result.dispatch_repos[dispatch.key].path is not None
                    else None,
                    "source": result.dispatch_repos[dispatch.key].source,
                },
                "finish_targets": [_finish_target(t) for t in result.plan.finish_targets.get(dispatch.key, ())],
                "key": dispatch.key,
                "path": dispatch.slug,
                "phase": dispatch.phase,
                "kind": dispatch.kind,
                "effort": dispatch.effort,
                "skill": dispatch.skill,
                "mode": dispatch.mode,
                "agent": dispatch.agent,
                "model": dispatch.model,
                "provenance": dispatch_payload(result.plan.dispatch_resolutions[dispatch.key])["provenance"],
                "reasoning_effort": dispatch.reasoning_effort,
                "placement": _placement(result.plan.placements.get(dispatch.key)),
                "merge_target": dispatch.merge_target,
                "auto_merge": dispatch.auto_merge,
                "human_checkpoints": _checkpoints(result.plan.human_checkpoints.get(dispatch.key)),
                "loadout": _loadout_dispatch(result.plan.loadouts.get(dispatch.key)),
                "prompt": dispatch.prompt,
            }
            for dispatch in result.dispatches
        ],
        "advances": [
            {
                "path": advance.path,
                "reason": advance.reason,
                "mode": advance.mode,
            }
            for advance in result.advances
        ],
        "blocked": [{"path": item.path, "kind": item.kind, "reason": item.reason} for item in result.blocked],
        "decisions": {
            "owner_path": result.decisions_owner_path,
            "ledger_path": result.decisions_ledger_path,
            "open": [_decision(entry) for entry in result.open_decisions],
            "assumed": [_decision(entry) for entry in result.assumed_decisions],
            "counts": dict(result.decision_counts),
        },
        "holds": [_hold(hold) for hold in result.holds],
        "warnings": list(result.warnings),
    }


# ---------------------------------------------------------------------------
# reconcile-context
# ---------------------------------------------------------------------------


def reconcile_payload(context: ReconcileContext) -> dict[str, Any]:
    """All fourteen donor fields, at their donor names and nesting."""
    return {
        "owner_path": context.owner_path,
        "path": context.path,
        "spec_path": context.spec_path,
        "spec_anchor_commit": context.spec_anchor_commit,
        "anchor_source": context.anchor_source,
        "commit_range": context.commit_range,
        "landed_siblings": [
            {"path": sibling.path, "resolved_in": sibling.resolved_in, "affects": list(sibling.affects)}
            for sibling in context.landed_siblings
        ],
        "touched_paths": list(context.touched_paths),
        "commits_since": [{"sha": commit.sha, "subject": commit.subject} for commit in context.commits_since],
        "cited_decisions": [
            {"id": cited.id, "status": cited.status, "question": cited.question} for cited in context.cited_decisions
        ],
        "contradictions": [
            {"id": cited.id, "status": cited.status, "question": cited.question} for cited in context.contradictions
        ],
        "has_open_decision": context.has_open_decision,
        "diff_command": context.diff_command,
        "warnings": list(context.warnings),
    }


def accept_integration_payload(result: AcceptIntegrationResult) -> dict[str, Any]:
    """Attested finish evidence and the ledger entry recording who accepted it."""
    return {
        "path": result.path,
        "repo": result.repo,
        "source_branch": result.source_branch,
        "source_commit": result.source_commit,
        "target_branch": result.target_branch,
        "evidence": result.evidence,
        "accepted_by": result.accepted_by,
        "reason": result.reason,
        "decision_id": result.decision_id,
        "receipt_path": result.receipt_path,
        "ledger_path": result.ledger_path,
        "applied": result.applied,
        "refusal": None if result.refusal is None else {"reason": result.refusal, "detail": result.detail},
    }


def integrate_payload(result: IntegrateResult) -> dict[str, Any]:
    """Code-repository integration, including a landed merge whose receipt was refused."""
    return {
        "path": result.path,
        "repo": result.repo,
        "strategy": result.strategy,
        "strategy_source": result.strategy_source,
        "source_branch": result.source_branch,
        "source_commit": result.source_commit,
        "target_branch": result.target_branch,
        "target_worktree": result.target_worktree,
        "target_before": result.target_before,
        "result_commit": result.result_commit,
        "outcome": result.outcome,
        "conflicts": list(result.conflicts),
        "receipt_path": result.receipt_path,
        "applied": result.applied,
        "refusal": None if result.refusal is None else {"reason": result.refusal, "detail": result.detail},
    }


def migrate_placement_payload(plan: MigrationPlan, result: MigrationResult | None = None) -> dict[str, Any]:
    """`gw work migrate-placement`: the plan (rows, blockers, orphans, strips) and, once applied, its result."""
    return {
        "mode": "plan" if result is None else "apply",
        "nothing_to_migrate": plan.nothing_to_migrate,
        "refusal": plan.refusal if result is None or result.refusal is None else result.refusal,
        "rows": [
            {
                "item": row.item,
                "repo": row.repo,
                "worktree": row.worktree,
                "branch": row.branch,
                "action": row.action,
                "reason": row.reason,
            }
            for row in plan.rows
        ],
        "blockers": [
            {
                "item": blocker.item,
                "repo": blocker.repo,
                "worktree": blocker.worktree,
                "legacy_branch": blocker.legacy_branch,
                "computed_branch": blocker.computed_branch,
                "commands": list(blocker.commands),
            }
            for blocker in plan.blockers
        ],
        "orphans": [{"repo": orphan.repo, "branch": orphan.branch} for orphan in plan.orphans],
        "strips": list(plan.strips),
        "workspace_stamps": [
            {"item": stamp.item, "worktree": stamp.worktree, "branch": stamp.branch, "ahead": stamp.ahead}
            for stamp in plan.workspace_stamps
        ],
        "result": None
        if result is None
        else {
            "removed_worktrees": list(result.removed_worktrees),
            "deleted_branches": list(result.deleted_branches),
            "stripped": list(result.stripped),
            "failed_step": result.failed_step,
            "commit": commit_payload(result.commit),
        },
    }


def place_payload(result: PlaceResult) -> dict[str, Any]:
    """The explicit `gw work place` contract, including predicted effects."""
    placement = result.placement
    commit = result.workspace_commit
    pruned = result.pruned
    return {
        "path": result.path,
        "mode": result.mode,
        "dry_run": result.dry_run,
        "repo": None if placement is None else {"name": placement.repo_name, "path": str(placement.repo_root)},
        "placement": None
        if placement is None
        else {
            "branch": placement.branch,
            "worktree": str(placement.worktree),
            "parent_branch": placement.parent_branch,
            "parent_worktree": str(placement.parent_worktree),
            "owner_path": placement.owner_path,
            "slug": placement.slug,
        },
        "chain": [
            {
                "path": step.placement.path,
                "repo": step.placement.repo_name,
                "branch": step.placement.branch,
                "worktree": str(step.placement.worktree),
                "action": step.action,
                "refresh": None
                if step.refresh is None
                else {
                    "kind": step.refresh.kind,
                    "from": step.refresh.from_sha,
                    "to": step.refresh.to_sha,
                },
                "orca": step.orca,
            }
            for step in result.chain
        ],
        "start_sha": None
        if result.start_sha is None
        else {
            "before": result.start_sha[0],
            "after": result.start_sha[1],
        },
        "workspace_commit": None
        if commit is None
        else {
            "status": commit.status,
            "sha": commit.sha,
            "paths": list(commit.paths),
        },
        "dirty_workspace_paths": list(result.dirty_workspace_paths),
        "pruned": _prune_payload(pruned),
        "refusal": None
        if result.refusal is None
        else {
            "kind": result.refusal.kind,
            "detail": result.refusal.detail,
        },
        "warnings": [
            *result.warnings,
            *([] if result.application is None else [f"apply: {failure}" for failure in result.application.failures]),
        ],
    }
