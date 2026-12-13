"""Explicit `gw work` projections: exact keys, None-vs-empty distinctions, path keys."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from types import SimpleNamespace as ns

from gw_kernel.workspace.commits import CommitOutcome
from gw_kernel.workspace.dispatch import packaged_rules_matching, resolve_dispatch
from gw_orchestrate.dispatch import DispatchFailure, DispatchResult, ObservedPlacement
from gw_orchestrate.dispatch_record import Overrides
from gw_orchestrate.reroute import RerouteResult
from gw_orchestrate.wait import Absorbed, WaitResult
from gw_pipeline.placement import EffectivePlacement
from gw_wire import config as wire_config
from gw_wire import work
from gw_wire.jsonable import commit_payload
from gw_work.ahead_behind import AheadBehindRow
from gw_work.commands import BoardRow, DispatchExplanation, OpenDecision
from gw_work.reconcile import CitedDecision, CommitRef, LandedSibling, ReconcileContext
from samples_work import (
    BUNDLE,
    advance,
    archive_run,
    bare_next,
    decision,
    filing,
    next_result,
    overturn,
    path_mutation,
    regen,
    status,
)
from work_tracker_okf.decisions import Decision
from work_tracker_okf.workflow import Blocker, Transition


def test_transition_projects_the_unresolved_baseline_request() -> None:
    assert work._transition(Transition(phase="plan", stamp_baseline=True))["stamp_baseline"] is True
    assert work._transition(Transition())["stamp_baseline"] is False


def test_commit_projection() -> None:
    outcome = CommitOutcome("committed", "abc123", "workspace: t", ("okf/work/a.md",), None)
    assert commit_payload(outcome) == {
        "status": "committed",
        "sha": "abc123",
        "subject": "workspace: t",
        "paths": ["okf/work/a.md"],
        "reason": None,
    }
    assert commit_payload(None) is None


def test_mutation_payloads_include_commit_outcome() -> None:
    outcome = CommitOutcome("committed", "abc123", "workspace: t", ("okf/work/a.md",), None)
    advanced = advance(applied=True)
    advanced.application = SimpleNamespace(**vars(advanced.application))
    advanced.application.commit = outcome
    assert work.advance_payload(advanced, "work/a")["commit"] == commit_payload(outcome)
    assert work.advance_payload(advance(applied=False), "work/a")["commit"] is None
    assert work.file_payload(filing(applied=False))["commit"] is None
    assert work.regen_index_payload(regen(applied=False))["commit"] is None
    archived = work.archive_payload(archive_run(applied=False), dry_run=True)
    assert archived["commit"] is None and archived["wiki_commit"] is None
    assert work.path_mutation_payload(path_mutation(applied=False))["commit"] is None
    assert work.decision_payload(decision(planned=False))["commit"] is None
    assert work.overturn_payload(overturn(applied=False))["commit"] is None


def test_path_mutation_sources_only_projects_batches() -> None:
    result = path_mutation(applied=False)
    unchanged = work.path_mutation_payload(result)
    assert "sources" not in unchanged
    assert work.path_mutation_payload(result, sources=()) == unchanged
    assert work.path_mutation_payload(result, sources=("work/a",)) == unchanged
    payload = work.path_mutation_payload(result, sources=("work/a", "work/b"))
    assert payload["sources"] == ["work/a", "work/b"]
    assert list(payload)[:2] == ["path_mapping", "sources"]
    assert json.loads(json.dumps(payload)) == payload


def test_advance_projects_a_gate_bypass() -> None:
    assert work.advance_payload(advance(applied=True), "work/a")["gate_bypass"] is None
    assert work.advance_payload(advance(applied=True, bypass=True), "work/a")["gate_bypass"] == {
        "code": "no-start-sha",
        "reason": "r",
        "actor": "pat",
        "detail": "d",
        "decision_id": "D-001",
    }


def test_next_projects_normalization_commits() -> None:
    outcome = CommitOutcome("committed", None, "workspace: normalize", ("okf/work/a.md",), None)
    result = next_result(full=True)
    result.application.commits = (outcome,)
    assert work.next_payload(result, bundle_root=BUNDLE)["commits"] == [commit_payload(outcome)]


def test_next_projects_the_loadout_only_while_one_is_in_force() -> None:
    result = next_result(full=True)
    assert "loadout" not in work.next_payload(result, bundle_root=BUNDLE)
    result.loadout = ns(name="fast", content_hash="b" * 64, dropped=("env",), warnings=("w",))
    assert work.next_payload(result, bundle_root=BUNDLE)["loadout"] == {
        "name": "fast",
        "content_hash": "b" * 64,
        "dropped": ["env"],
        "warnings": ["w"],
    }


def _wait_message(**over: object) -> dict:
    base = {
        "id": "m1",
        "type": "worker_done",
        "subject": "s",
        "body": "b",
        "from_": "term_1",
        "created_at": "2026-09-27T18:00:00Z",
        "payload": {"dispatchId": "ctx_1"},
        "payload_raw": None,
    }
    return {**base, **over}


def test_wait_payload_exact_event_shape() -> None:
    result = WaitResult(
        status="event",
        run_id="run_1",
        delivery_id="dlv_1",
        messages=(_wait_message(),),
        absorbed=(Absorbed("m0", "worker_done", "ctx_0", "duplicate-completion"),),
        self_acked=1,
        rebound=False,
        sleep_gap_s=None,
        waited_s=312,
    )
    assert work.wait_payload(result) == {
        "status": "event",
        "run_id": "run_1",
        "delivery_id": "dlv_1",
        "messages": [
            {
                "id": "m1",
                "type": "worker_done",
                "subject": "s",
                "body": "b",
                "from": "term_1",
                "created_at": "2026-09-27T18:00:00Z",
                "payload": {"dispatchId": "ctx_1"},
            }
        ],
        "absorbed": [
            {"message_id": "m0", "type": "worker_done", "dispatch_id": "ctx_0", "reason": "duplicate-completion"}
        ],
        "self_acked": 1,
        "rebound": False,
        "sleep_gap": None,
        "waited_s": 312,
        "pending_questions": None,
        "warnings": [],
        "liveness": None,
    }


def test_wait_payload_timeout_with_sleep_gap_and_raw_payload() -> None:
    result = WaitResult(
        status="timeout",
        run_id="run_1",
        delivery_id=None,
        messages=(_wait_message(payload=None, payload_raw="{bad"),),
        absorbed=(),
        self_acked=0,
        rebound=True,
        sleep_gap_s=3000,
        waited_s=600,
    )
    payload = work.wait_payload(result)
    assert payload["sleep_gap"] == {"seconds": 3000}
    assert payload["messages"][0]["payload"] == "{bad"
    assert payload["rebound"] is True and payload["pending_questions"] is None and payload["liveness"] is None
    json.dumps(payload)


def test_worker_dispatch_payload_exact_success_shape() -> None:
    result = DispatchResult(
        status="dispatched",
        key="work/a#execute",
        run_id="run_1",
        task_id="task_1",
        task_title="Implement A",
        display_name="A",
        dispatch_id="ctx_1",
        terminal="term_1",
        placement=ObservedPlacement("/wt", "feature/a", "A", ("created",), "a" * 40),
        recorded="written",
        probe="submitted-heartbeat",
        delivery="verified",
        record_path="/record.json",
    )
    payload = work.dispatch_payload(result)
    assert set(payload) == {
        "ok",
        "status",
        "key",
        "task_id",
        "task_title",
        "display_name",
        "dispatch_id",
        "run_id",
        "terminal",
        "placement",
        "recorded",
        "probe",
        "delivery",
        "loadout",
        "record_path",
        "failure",
    }
    assert "error" not in payload
    assert payload == {
        "ok": True,
        "status": "dispatched",
        "key": "work/a#execute",
        "task_id": "task_1",
        "task_title": "Implement A",
        "display_name": "A",
        "dispatch_id": "ctx_1",
        "run_id": "run_1",
        "terminal": "term_1",
        "placement": {
            "path": "/wt",
            "branch": "feature/a",
            "display_name": "A",
            "notes": ["created"],
            "start_sha": "a" * 40,
        },
        "recorded": "written",
        "probe": "submitted-heartbeat",
        "delivery": "verified",
        "loadout": None,
        "record_path": "/record.json",
        "failure": None,
    }
    assert json.loads(json.dumps(payload)) == payload


def test_worker_dispatch_payload_carries_the_loadout_outcome() -> None:
    from gw_orchestrate.loadout_receipt import LoadoutOutcome

    result = DispatchResult(
        status="dispatched",
        key="work/a#execute",
        run_id="run_1",
        loadout=LoadoutOutcome("unconfirmed", "no receipt", ("w",)),
    )
    payload = work.dispatch_payload(result)
    assert payload["loadout"] == {"outcome": "unconfirmed", "detail": "no receipt", "warnings": ["w"]}
    assert json.loads(json.dumps(payload)) == payload


def test_dispatch_resolution_keyword_remains_supported() -> None:
    resolution = resolve_dispatch({"stage": "plan"}, rules=())
    assert work.dispatch_payload(resolution=resolution) == work.dispatch_payload(resolution)


def test_dispatch_payload_names_the_loadout_and_what_it_supplied(tmp_path) -> None:
    from gw_kernel.workspace.dispatch import bind_loadouts, parse_rules
    from loadouts_io import resolve_loadout

    (tmp_path / "fast.md").write_text("---\nagent: claude\nmodel: haiku\n---\n", encoding="utf-8", newline="\n")
    resolved = resolve_loadout(tmp_path, "fast").resolved
    assert resolved is not None
    rules = bind_loadouts(
        parse_rules([{"match": {}, "loadout": "fast"}], source="/w/dispatch.yaml", attributes=frozenset()),
        lambda name, origin: resolved,
    )
    payload = work.dispatch_payload(resolve_dispatch({"stage": "plan"}, rules=rules))
    assert payload["profile"]["loadout"] == "fast" and payload["profile"]["model"] == "haiku"
    assert payload["provenance"]["model"]["loadout"] == "fast" and payload["provenance"]["model"]["reason"] == "loadout"
    assert payload["provenance"]["loadout"]["loadout"] == "fast"
    assert "loadout" not in work.dispatch_payload(resolve_dispatch({"stage": "plan"}, rules=()))["profile"]
    assert json.loads(json.dumps(payload)) == payload


def test_worker_dispatch_payload_failure_shape() -> None:
    result = DispatchResult(
        status=None,
        key="work/a#execute",
        run_id="run_1",
        failure=DispatchFailure("launch", "unsent", "worker did not launch", task_id="task_1", refusal="unavailable"),
    )
    payload = work.dispatch_payload(result)
    assert payload["ok"] is False
    assert payload["placement"] is None
    assert payload["failure"] == {
        "step": "launch",
        "reason": "unsent",
        "detail": "worker did not launch",
        "task_id": "task_1",
        "dispatch_id": None,
        "refusal": "unavailable",
    }
    assert "error" not in payload
    assert json.loads(json.dumps(payload)) == payload


def test_reroute_payload_success_and_failure_shapes() -> None:
    success = RerouteResult(
        status="rerouted",
        key="work/a#execute",
        run_id="run_2",
        reason="retry",
        superseded_task_id="task_1",
        superseded_dispatch_id="ctx_1",
        overrides=Overrides(agent="codex", model="gpt-6-sol", effort="high"),
        record_path="/record.json",
    )
    payload = work.reroute_payload(success)
    assert set(payload) == {
        "ok",
        "status",
        "key",
        "run_id",
        "reason",
        "superseded_task_id",
        "superseded_dispatch_id",
        "overrides",
        "record_path",
        "failure",
    }
    assert payload == {
        "ok": True,
        "status": "rerouted",
        "key": "work/a#execute",
        "run_id": "run_2",
        "reason": "retry",
        "superseded_task_id": "task_1",
        "superseded_dispatch_id": "ctx_1",
        "overrides": {"agent": "codex", "model": "gpt-6-sol", "effort": "high"},
        "record_path": "/record.json",
        "failure": None,
    }
    assert "error" not in payload
    assert json.loads(json.dumps(payload)) == payload

    failure = RerouteResult(
        status=None,
        key="work/a#execute",
        run_id="run_2",
        reason="retry",
        failure=DispatchFailure("reroute", "unsent", "task unavailable"),
    )
    failed = work.reroute_payload(failure)
    assert failed["ok"] is False
    assert failed["overrides"] is None
    assert failed["failure"] == {
        "step": "reroute",
        "reason": "unsent",
        "detail": "task unavailable",
        "task_id": None,
        "dispatch_id": None,
        "refusal": None,
    }
    assert "error" not in failed
    assert json.loads(json.dumps(failed)) == failed


def test_archive_payload_wiki_block_empty_planned_applied() -> None:
    empty = work.archive_payload(archive_run(applied=False), dry_run=True)["wiki"]
    assert empty == {
        "tokens": [],
        "path_mapping": {},
        "skipped": [],
        "refusals": [],
        "archived": [],
        "indexes": [],
        "failures": [],
    }

    planned = work.archive_payload(archive_run(applied=False, wiki=True), dry_run=True)["wiki"]
    assert planned["tokens"] == ["sources/one"]
    assert planned["path_mapping"] == {"sources/one.md": "sources/_archive/one.md"}
    assert planned["skipped"] == [{"token": "sources/two", "reason": "not-eligible", "detail": "d"}]
    assert planned["archived"] == [] and planned["indexes"] == [] and planned["failures"] == []

    applied = work.archive_payload(archive_run(applied=True, wiki=True), dry_run=False)["wiki"]
    assert applied["archived"] == ["sources/one"]
    assert applied["indexes"] == ["sources/_archive/index.md"]
    assert applied["failures"] == ["sources/x.md: io -- boom"]
    assert applied["refusals"] == [{"path": "sources/r.md", "kind": "k", "detail": "late"}]


def test_rollup_projects_open_paths() -> None:
    payload = work._rollup(SimpleNamespace(total=2, terminal=1, open_paths=("work/feature-a",)))
    assert payload == {"total": 2, "terminal": 1, "open_paths": ["work/feature-a"]}


def test_status_payload_carries_not_started() -> None:
    assert work.status_payload(status(resume=False))["not_started"] == 2


def test_normalized_payload_is_path_keyed_and_uses_canonical_source_fields() -> None:
    parent = SimpleNamespace(
        path="work/release-r",
        ref=SimpleNamespace(source_id="design", resource="/work/release-r/references/01-design.md"),
    )
    selected = SimpleNamespace(
        path="work/release-r/children/epic-e",
        ref=SimpleNamespace(
            source_id="design",
            resource="/work/release-r/children/epic-e/references/01-design.md",
        ),
    )
    result = SimpleNamespace(
        selected_path=selected.path,
        application=SimpleNamespace(normalized=(parent.path, selected.path), commits=()),
        normalizations=(parent, selected),
    )

    assert work.normalized_payload(result) == [
        {"path": parent.path, "source_id": "design", "resource": parent.ref.resource},
        {"path": selected.path, "source_id": "design", "resource": selected.ref.resource},
    ]


def test_reconcile_payload_freezes_owner_and_path_keys() -> None:
    context = ReconcileContext(
        owner_path="work/epic-e",
        path="work/epic-e/children/feature-a",
        spec_path="work/x/references/01-design.md",
        spec_anchor_commit="abc",
        anchor_source="spec-git-history",
        commit_range="abc..HEAD",
        landed_siblings=(LandedSibling("work/epic-e/children/feature-b", "deadbee", ("packages/a",)),),
        touched_paths=("packages/a",),
        commits_since=(CommitRef("deadbee", "feat: a"),),
        cited_decisions=(CitedDecision("D-001", "answered", "q?"),),
        warnings=("partial",),
    )
    payload = work.reconcile_payload(context)
    assert payload["owner_path"] == "work/epic-e"
    assert payload["path"] == "work/epic-e/children/feature-a"
    assert payload["landed_siblings"][0]["path"].endswith("feature-b")
    assert "slug" not in payload and "epic_slug" not in payload


def test_projection_helpers_cover_live_and_preview_shapes(tmp_path: Path) -> None:
    finding = SimpleNamespace(code="x", severity="warn", message="m", spec="s", path="work/a.md", line=7)
    transition = SimpleNamespace(
        phase="execute",
        work_status="in-progress",
        document_status="stable",
        requires=("owner",),
        sync_plan_table=True,
        stamp_source="plan",
        stamp_baseline=False,
    )
    assert work._transition(transition)["requires"] == ["owner"]
    assert work._finding(finding)["line"] == 7
    assert work._refusal(SimpleNamespace(path="work/a", kind="bad", detail="why"))["kind"] == "bad"
    assert work._application(None) == {"applied": False, "rolled_back": False, "failures": [], "commit": None}

    result = SimpleNamespace(
        requested_path="work/e",
        finish_targets=(),
        selected_path="work/a",
        descent=SimpleNamespace(path=("work/e", "work/a"), leaf=None, blocked_at="work/a", reason="blocked"),
        route=SimpleNamespace(blockers=(Blocker("invalid", "base"),)),
        dispatch_preflight=None,
    )
    assert work.descent_payload(result)["from"] == "work/e"
    assert work.next_blockers(result)[-1] == "--descend: blocked"

    application = SimpleNamespace(rolled_back=True, failures=("failed",), warnings=("warning",), ok=False, commit=None)
    update = SimpleNamespace(path=tmp_path / "index.md", changed=True)
    refusal = SimpleNamespace(path="work/a", kind="conflict", detail="changed")
    stripped = SimpleNamespace(path=tmp_path / "children" / "_archive" / "index.md", changed=True)
    regen = SimpleNamespace(
        application=application,
        plans=(update,),
        mutation=SimpleNamespace(warnings=("planned",), refusals=(refusal,)),
        marker_strips=(stripped,),
    )
    assert work.regen_index_payload(regen)["rolled_back"] is True
    assert work.regen_index_payload(regen)["indexes"] == [str(update.path), str(stripped.path)]

    archive_run = SimpleNamespace(
        ok=False,
        conflict=("work/a",),
        plan=SimpleNamespace(path_mapping={"work/a": "work/_archive/a"}, warnings=("p",), refusals=(refusal,)),
        result=SimpleNamespace(
            written=("work/index.md", "work/a.md"), warnings=("a",), rolled_back=False, failures=(), commit=None
        ),
        wiki_plan=SimpleNamespace(tokens=(), skipped=(), moves=SimpleNamespace(moves=(), refusals=())),
        wiki=None,
        wiki_commit=None,
        pointer_cleared=True,
        logged="archived",
        pruned=None,
        prune_warnings=(),
    )
    archived = work.archive_payload(archive_run, dry_run=False)
    assert archived["indexes"] == ["work/index.md"] and archived["conflict"] == ["work/a"]

    mutation = SimpleNamespace(
        plan=SimpleNamespace(
            path_mapping={"work/a": "work/e/children/a"},
            writes=(SimpleNamespace(member="work/index.md"),),
            warnings=("p",),
            refusals=(refusal,),
        ),
        application=application,
    )
    assert work.path_mutation_payload(mutation)["indexes"] == ["work/index.md"]


def test_complex_payloads_project_explicit_current_fields(tmp_path: Path) -> None:
    entry = SimpleNamespace(
        id="D-001",
        number=1,
        question="Why?",
        status="answered",
        affects=("work/a",),
        decided="user",
        supersedes=None,
        prose="Answer",
        hold=None,
        phase=None,
        checkpoint=None,
    )
    owner = SimpleNamespace(owner_path="work/e", redirected_from="work/a", ledger=tmp_path / "ledger.md")
    plan = SimpleNamespace(primary=entry, superseded=SimpleNamespace(id="D-000"), refusal=None)
    decision_result = SimpleNamespace(
        owner=owner,
        plan=plan,
        application=SimpleNamespace(rolled_back=False, failures=(), commit=None),
        entries=(entry,),
        counts={"answered": 1},
        warnings=("w",),
    )
    assert work.decision_payload(decision_result)["requested_path"] == "work/a"

    overturn = SimpleNamespace(
        owner=owner,
        plan=SimpleNamespace(
            decision=plan,
            filing=SimpleNamespace(filing=SimpleNamespace(path="work/t", target=tmp_path / "t.md")),
            refusal=None,
        ),
        application=SimpleNamespace(mutation=SimpleNamespace(rolled_back=False, failures=(), ok=True, commit=None)),
        warnings=("w",),
    )
    assert work.overturn_payload(overturn)["follow_up_filed"] is True

    dispatch = SimpleNamespace(
        key="work/a#execute",
        slug="work/a",
        phase="execute",
        kind="Feature",
        effort="medium",
        skill="tdd",
        mode="worktree",
        agent="codex",
        model="m",
        reasoning_effort="high",
        merge_target="main",
        auto_merge=True,
        prompt="go",
    )
    orchestration = SimpleNamespace(
        path="work/e",
        terminal=False,
        max_parallel=2,
        slots_free=1,
        max_attend=1,
        attend_slots_free=0,
        supervise_merges=False,
        live_finishes=(),
        live=("x",),
        dispatches=(dispatch,),
        dispatch_repos={dispatch.key: SimpleNamespace(name="code", path=Path("/code"), source="sole")},
        plan=SimpleNamespace(
            finish_targets={},
            dispatch_resolutions={dispatch.key: resolve_dispatch({"stage": "execute", "has_plan": True}, rules=())},
            human_checkpoints={},
            placements={},
            loadouts={},
        ),
        advances=(SimpleNamespace(path="work/b", reason="done", mode="return"),),
        blocked=(SimpleNamespace(path="work/c", kind="dependency", reason="wait"),),
        decisions_owner_path="work/e",
        decisions_ledger_path="ledger",
        open_decisions=(entry,),
        assumed_decisions=(entry,),
        decision_counts={"open": 1},
        holds=(),
        warnings=("w",),
        code_repo="/code",
        code_repo_name="code",
        code_repo_source="sole",
    )
    orchestrate_result = work.orchestrate_payload(orchestration)
    assert orchestrate_result["max_attend"] == 1
    assert orchestrate_result["attend_slots_free"] == 0
    assert list(orchestrate_result)[:6] == [
        "path",
        "terminal",
        "max_parallel",
        "slots_free",
        "max_attend",
        "attend_slots_free",
    ]
    assert orchestrate_result["dispatches"][0]["path"] == "work/a"
    assert orchestrate_result["dispatches"][0]["auto_merge"] is True
    assert orchestrate_result["dispatches"][0]["human_checkpoints"] is None
    assert orchestrate_result["dispatches"][0]["placement"] is None
    assert orchestrate_result["dispatches"][0]["loadout"] is None
    assert "worktree" not in orchestrate_result["dispatches"][0]
    assert orchestrate_result["advances"][0]["mode"] == "return"
    assert orchestrate_result["supervise_merges"] is False
    assert orchestrate_result["holds"] == []
    assert orchestrate_result["repo"] == {"name": "code", "path": "/code", "source": "sole"}


def test_orchestrate_dispatches_project_human_checkpoints_or_null() -> None:
    from samples_work import WORK

    busy = WORK["work.orchestrate_payload"][0]()
    assert busy["dispatches"][0]["human_checkpoints"] == {"status": "declared", "items": ["Task 2: skim"]}


def test_orchestrate_dispatches_project_the_loadout_and_its_warnings() -> None:
    from samples_work import WORK

    busy = WORK["work.orchestrate_payload"][0]()
    assert busy["dispatches"][0]["loadout"] == {
        "name": "fast",
        "content_hash": "a" * 64,
        "dropped": ["env"],
        "warnings": ["loadout 'fast': env is dropped"],
    }


def test_orchestrate_payload_projects_live_finishes() -> None:
    from samples_work import WORK

    busy, idle = (sample() for sample in WORK["work.orchestrate_payload"])
    [entry] = busy["live_finishes"]
    assert {key: entry[key] for key in ("key", "path", "merge_target", "auto_merge")} == {
        "key": "x",
        "path": "work/f",
        "merge_target": "epic/e-1a2b3c4d",
        "auto_merge": True,
    }
    assert [t["default_strategy"] for t in entry["finish_targets"]] == ["squash"]
    assert idle["live_finishes"] == []


def test_orchestrate_payload_carries_holds() -> None:
    decision = SimpleNamespace(
        id="D-004",
        number=4,
        question="resume?",
        status="open",
        affects=("work/f",),
        decided=None,
        supersedes=None,
        prose="",
        hold="park",
        phase="execute",
        checkpoint="/work/f/references/03-execute-checkpoint-D-004.md",
    )
    hold = SimpleNamespace(
        path="work/f", owner_path="work/f", ledger_path="/ws/okf/work/f/references/00-decisions.md", decision=decision
    )
    result = SimpleNamespace(
        path="work/e",
        terminal=False,
        slots_free=0,
        max_parallel=1,
        max_attend=1,
        attend_slots_free=0,
        supervise_merges=False,
        live=(),
        live_finishes=(),
        dispatches=(),
        advances=(),
        blocked=(),
        decisions_owner_path="work/e",
        decisions_ledger_path="ledger",
        open_decisions=(),
        assumed_decisions=(),
        decision_counts={},
        holds=(hold,),
        warnings=(),
        code_repo=None,
    )
    payload = work.orchestrate_payload(result)
    assert payload["holds"] == [
        {
            "path": "work/f",
            "owner_path": "work/f",
            "ledger_path": "/ws/okf/work/f/references/00-decisions.md",
            "decision": {
                "id": "D-004",
                "number": 4,
                "question": "resume?",
                "status": "open",
                "affects": ["work/f"],
                "decided": None,
                "supersedes": None,
                "prose": "",
                "hold": "park",
                "phase": "execute",
                "checkpoint": "/work/f/references/03-execute-checkpoint-D-004.md",
            },
        }
    ]


def test_work_list_payload_maps_parent_path_to_parent() -> None:
    item = ns(
        path="work/e/children/a",
        type="Feature",
        title="A",
        work_status="open",
        phase="plan",
        effort="medium",
        owner=None,
        parent_path="work/e",
        updated="2026-09-19",
    )
    placement = EffectivePlacement("code", "/w/a", "feature/a", None, "computed")

    assert work.work_list_payload([BoardRow(item, placement), BoardRow(item, None)]) == {
        "items": [
            {
                "path": "work/e/children/a",
                "type": "Feature",
                "title": "A",
                "work_status": "open",
                "phase": "plan",
                "effort": "medium",
                "owner": None,
                "parent": "work/e",
                "updated": "2026-09-19",
                "placement": {"repo": "code", "branch": "feature/a", "worktree": "/w/a", "source": "computed"},
            },
            {
                "path": "work/e/children/a",
                "type": "Feature",
                "title": "A",
                "work_status": "open",
                "phase": "plan",
                "effort": "medium",
                "owner": None,
                "parent": "work/e",
                "updated": "2026-09-19",
                "placement": None,
            },
        ]
    }


def test_dispatch_explain_payload_with_a_dispatch() -> None:
    resolution = resolve_dispatch({"stage": "plan"}, rules=())
    row = packaged_rules_matching({"stage": "plan"})[0]
    explanation = DispatchExplanation(
        path="work/a",
        attributes={"stage": "plan", "has_spec": True},
        packaged_rules=(row,),
        rules=((row, True),),
        resolution=resolution,
        next_result=ns(route=ns(blockers=()), descent=None, dispatch_preflight=None),
    )

    payload = work.dispatch_explain_payload(explanation)

    assert payload["path"] == "work/a"
    assert payload["attributes"] == {"stage": "plan", "has_spec": True}
    assert payload["packaged_rules"] == [wire_config.rule_payload(row)]
    assert payload["rules"] == [{**wire_config.rule_payload(row), "matched": True}]
    assert {"profile": payload["profile"], "provenance": payload["provenance"]} == work.dispatch_payload(resolution)
    assert payload["blockers"] == []


def _queue_entry(title: str, path: str, *, resolution, preflight, requires=("owner",), blockers=()):
    return ns(
        item=ns(title=title),
        result=ns(
            selected_path=path,
            state=ns(type="Feature", phase="plan", work_status="open"),
            route=ns(reason="plan it", blockers=blockers, on_dispatch=ns(requires=requires)),
            descent=None,
            dispatch_resolution=resolution,
            dispatch_preflight=preflight,
        ),
    )


def test_work_queue_payload_follows_next_payloads_rules() -> None:
    resolution = resolve_dispatch({"stage": "plan"}, rules=())
    ready = _queue_entry("A", "work/a", resolution=resolution, preflight=None)
    refused = _queue_entry("B", "work/b", resolution=None, preflight="dispatch.yaml: rule 0: bad")
    blocked = ns(
        item=ns(title="E"),
        result=ns(
            selected_path="work/e",
            state=ns(type="Epic", phase="execute", work_status="in-progress"),
            route=ns(reason="waiting", blockers=(Blocker("invalid", "waiting on children"),), on_dispatch=None),
            descent=None,
            dispatch_resolution=None,
            dispatch_preflight=None,
        ),
    )

    rows = work.work_queue_payload([ready, refused, blocked])["items"]

    assert rows[0] == {
        "path": "work/a",
        "type": "Feature",
        "title": "A",
        "phase": "plan",
        "work_status": "open",
        "skill": resolution.profile.skill,
        "mode": resolution.profile.mode,
        "reason": "plan it",
        "blockers": [],
        "blocker_kinds": [],
        "requires": ["owner"],
    }
    assert (rows[1]["skill"], rows[1]["mode"], rows[1]["reason"], rows[1]["requires"]) == (None, None, None, [])
    assert rows[1]["blockers"] == ["dispatch.yaml: rule 0: bad"]
    assert (rows[2]["skill"], rows[2]["requires"], rows[2]["blockers"]) == (None, [], ["waiting on children"])


def test_dispatch_explain_payload_without_a_dispatch() -> None:
    explanation = DispatchExplanation(
        path="work/e",
        attributes=None,
        packaged_rules=None,
        rules=(),
        resolution=None,
        next_result=ns(
            route=ns(blockers=(Blocker("invalid", "waiting on children"),)), descent=None, dispatch_preflight="bad"
        ),
    )

    payload = work.dispatch_explain_payload(explanation)

    assert payload["attributes"] is None and payload["packaged_rules"] is None
    assert payload["profile"] is None and payload["provenance"] is None
    assert payload["blockers"] == ["waiting on children", "bad"]


def test_open_decisions_payload_reuses_the_decision_projection() -> None:
    entry = Decision(id="D-001", number=1, question="q", status="open", affects=("work/a", "packages/a"))
    ledger = Path("/b/work/e/references/00-decisions.md")
    record = OpenDecision(owner_path="work/e", ledger=ledger, held=("work/a",), decision=entry)

    assert work.open_decisions_payload([record]) == {
        "decisions": [
            {
                "owner_path": "work/e",
                "ledger_path": str(ledger),
                "held": ["work/a"],
                "entry": work._decision(entry),
            }
        ]
    }
    assert work.open_decisions_payload([]) == {"decisions": []}


def test_finish_target_projection_is_explicit_and_ordered() -> None:
    from gw_kernel.workspace.repos import ItemRepo
    from gw_pipeline.finish import FinishTarget
    from samples_work import BUNDLE, next_result

    result = next_result(full=True)
    result.finish_targets = (
        FinishTarget(ItemRepo("core", Path("/core"), "frontmatter"), "/core/epic", "epic/a", "main", "/core", "merge"),
        FinishTarget(ItemRepo(None, None, "sole"), "/ui/epic", "epic/a", "trunk", "/ui"),
    )
    result.state.phase = "finish"
    assert work.next_payload(result, bundle_root=BUNDLE)["finish_targets"] == [
        {
            "repo": {"name": "core", "path": "/core", "source": "frontmatter"},
            "worktree": "/core/epic",
            "source_branch": "epic/a",
            "target_branch": "main",
            "target_worktree": "/core",
            "default_strategy": "merge",
        },
        {
            "repo": {"name": None, "path": None, "source": "sole"},
            "worktree": "/ui/epic",
            "source_branch": "epic/a",
            "target_branch": "trunk",
            "target_worktree": "/ui",
            "default_strategy": "squash",
        },
    ]


def test_next_payload_projects_assembled_guidance_without_text() -> None:
    payload = work.next_payload(next_result(full=True), bundle_root=BUNDLE)
    assert payload["guidance"] == [
        {
            "path": "/adrs/x.md",
            "id": "D1",
            "kind": "claim",
            "why": "package directory packages/a",
            "tokens": 5,
            "score": None,
        }
    ]
    assert payload["guidance_judged"] is False
    assert payload["guidance_reused"] is True
    assert payload["guidance_warnings"] == ["no graph"]
    assert payload["guidance_file"] == str(Path("/ws/okf/work/a/references/guidance-design.md"))
    json.dumps(payload)


def test_next_payload_projects_null_token_counts() -> None:
    result = next_result(full=True)
    result.guidance.entries[0].tokens = None  # a SimpleNamespace sample
    payload = work.next_payload(result, bundle_root=BUNDLE)
    assert payload["guidance"][0]["tokens"] is None
    assert json.loads(json.dumps(payload))["guidance"][0]["tokens"] is None


def test_next_payload_always_carries_the_empty_guidance_form() -> None:
    payload = work.next_payload(next_result(full=False), bundle_root=BUNDLE)
    assert (payload["guidance"], payload["guidance_warnings"], payload["guidance_file"]) == ([], [], None)
    assert "guidance_judged" in payload and payload["guidance_judged"] is None
    assert "guidance_reused" in payload and payload["guidance_reused"] is None
    json.dumps(payload)


def test_next_payload_projects_a_judge_score_and_judged_true() -> None:
    result = next_result(full=True)
    result.guidance.entries[0].score = 0.75  # a SimpleNamespace sample
    result.guidance.judged = True
    payload = work.next_payload(result, bundle_root=BUNDLE)
    assert payload["guidance"][0]["score"] == 0.75 and payload["guidance_judged"] is True
    assert json.loads(json.dumps(payload))["guidance"][0]["score"] == 0.75


def test_next_payload_always_carries_repository_notes() -> None:
    result = next_result(full=True)
    assert work.next_payload(result, bundle_root=BUNDLE)["repository_notes"] == ["repository demo: advance pin"]
    assert work.next_payload(bare_next(), bundle_root=BUNDLE)["repository_notes"] == []


def test_filing_applied_requires_successful_nonempty_writes():
    from gw_pipeline.transactions import MutationApplication
    from samples_work import filing

    for failures, rolled_back, written, expected in (
        ((), False, ("work/a.md",), True),
        (("preflight failed",), False, (), False),
        (("validation failed",), True, ("work/a.md",), False),
        (("rollback failed",), False, ("work/a.md",), False),
        ((), False, (), False),
    ):
        outcome = filing(applied=False)
        outcome.application = MutationApplication("tx", Path("/journal"), (), written, (), (), failures, rolled_back)
        payload = work.file_payload(outcome)
        assert payload["applied"] is expected
        assert payload["failures"] == list(failures)
        assert payload["rolled_back"] is rolled_back
    outcome = filing(applied=False)
    assert work.file_payload(outcome)["applied"] is False
    outcome.plan.refusal = "collision"
    assert work.file_payload(outcome)["applied"] is False


def test_archive_projects_non_null_wiki_commit() -> None:
    result = archive_run(applied=True)
    result.wiki_commit = CommitOutcome(
        "committed",
        "wiki-sha",
        "workspace: archive wiki old-page",
        ("okf/concepts/old-page.md", "okf/archive/concepts/old-page.md"),
        None,
    )
    assert work.archive_payload(result, dry_run=False)["wiki_commit"] == {
        "status": "committed",
        "sha": "wiki-sha",
        "subject": "workspace: archive wiki old-page",
        "paths": ["okf/concepts/old-page.md", "okf/archive/concepts/old-page.md"],
        "reason": None,
    }


def test_ask_payload_shapes_success_and_refusal() -> None:
    from samples_work import WORK

    ok = WORK["work.ask_payload"][0]()
    assert ok == {
        "ok": True,
        "applied": True,
        "payload": {
            "path": str(Path("/ws/okf/work/a/references/asks/plan-001-choice.json")),
            "resource": "/work/a/references/asks/plan-001-choice.json",
        },
        "orca": {
            "question": "Pick.\n\ngw-ask: /work/a/references/asks/plan-001-choice.json",
            "options": "merge,hold",
        },
        "refusals": [],
    }
    refused = WORK["work.ask_payload"][1]()
    assert refused["ok"] is False and refused["payload"] is None and refused["orca"] is None
    assert refused["refusals"] == ["option-count"]


def test_ask_answer_payload_shapes_success_and_refusal() -> None:
    from samples_work import WORK

    ok = WORK["work.ask_answer_payload"][0]()
    assert ok["ok"] is True and ok["changed"] is True and ok["applied"] is True
    assert ok["payload"]["resource"] == "/work/a/references/asks/plan-001-choice.json"
    assert ok["reply_body"].startswith('{"ask": ')
    refused = WORK["work.ask_answer_payload"][1]()
    assert refused == {
        "ok": False,
        "applied": False,
        "changed": False,
        "payload": None,
        "reply_body": None,
        "refusals": ["payload-invalid"],
    }


def test_wait_liveness_preserves_empty_populated_and_uncomputed():
    from gw_orchestrate.wait import WaitResult

    resume = "Gate run r for work/a finished (exit 0). Run gw work gate wait work/a --run r, then continue the stage."
    gate_wait = {"run_id": "r", "path": "work/a", "terminal": "term_a", "state": "wake_failed", "resume_line": resume}
    for rows in (
        None,
        [],
        [{"handle": "ctx_1", "progress": None, "notes": ["no SDD ledger"]}],
        [{"handle": "ctx_1", "terminal": "term_a", "gate_wait": gate_wait}],
    ):
        result = WaitResult(
            status="event" if rows is None else "timeout",
            run_id="run_1",
            delivery_id=None,
            messages=(),
            absorbed=(),
            self_acked=0,
            rebound=False,
            sleep_gap_s=None,
            waited_s=1,
            liveness=rows,
        )
        assert work.wait_payload(result)["liveness"] == rows


QUESTION = {
    "message_id": "msg_0000000000b2",
    "label": "q-00b2",
    "dispatch_id": "ctx_b",
    "task_id": "task_b",
    "question": "Merge?",
    "options": ["merge", "hold"],
    "ask_resource": None,
    "asked_at": "2026-09-27T15:30:00Z",
}


def test_wait_payload_projects_pending_questions_and_null():
    base = WaitResult("timeout", "run_1", None, (), (), 0, False, None, 0)
    assert work.wait_payload(replace(base, pending_questions=(QUESTION,)))["pending_questions"] == [QUESTION]
    assert work.wait_payload(replace(base, pending_questions=()))["pending_questions"] == []
    assert work.wait_payload(replace(base, pending_questions=None))["pending_questions"] is None
    assert work.wait_payload(replace(base, warnings=("w",)))["warnings"] == ["w"]


def test_next_payload_projects_carried_context_in_registry_order() -> None:
    payload = work.next_payload(next_result(full=True), bundle_root=BUNDLE)
    frame = payload["carried_context"]
    assert list(frame["slots"]) == ["landed_since", "finish_obligations"]
    assert frame == {
        "slots": {
            "landed_since": {
                "title": "Landed since your design",
                "lines": ["- a landed"],
                "data": {"shas": ["abc"]},
                "warnings": [],
            },
            "finish_obligations": {
                "title": "Finish obligations",
                "lines": [],
                "data": {},
                "warnings": ["finish_obligations: unavailable: x"],
            },
        },
        "warnings": ["frame note"],
    }
    json.dumps(payload)


def test_next_payload_always_carries_the_empty_frame() -> None:
    payload = work.next_payload(next_result(full=False), bundle_root=BUNDLE)
    assert payload["carried_context"] == {"slots": {}, "warnings": []}
    assert type(payload["carried_context"]["slots"]) is dict
    json.dumps(payload)


def test_obligation_payload_shape() -> None:
    import json

    from gw_wire.work import obligation_payload
    from gw_work.obligations import ObligationRecord
    from work_tracker_okf.obligations import Obligation, ObligationPlan

    added = Obligation("Tag the release", "deferred", "2026-09-29")
    payload = obligation_payload(ObligationRecord(ObligationPlan("work/feature-a", (), (added,))))
    assert payload == {
        "path": "work/feature-a",
        "obligations": [{"text": "Tag the release", "origin": "deferred", "recorded": "2026-09-29"}],
        "before": [],
        "changed": True,
        "applied": False,
        "rolled_back": False,
        "failures": [],
        "commit": None,
        "warnings": [],
        "refusal": None,
    }
    json.dumps(payload)

    refused = obligation_payload(ObligationRecord(ObligationPlan("work/feature-a", (), (), "empty-text", "one line")))
    assert refused["refusal"] == {"reason": "empty-text", "detail": "one line"}
    assert refused["changed"] is False


def test_blocker_kinds_parallel_descend_and_preflight_entries() -> None:
    result = ns(
        route=ns(blockers=(Blocker("effort-required", "size it"),)),
        descent=ns(leaf=None, reason="no leaf"),
        dispatch_preflight="bad dispatch",
    )
    assert work.next_blocker_kinds(result) == ["effort-required", "descend", "dispatch-preflight"]
    assert len(work.next_blocker_kinds(result)) == len(work.next_blockers(result))


def test_next_payload_carries_unresolved_effort_and_path_candidates() -> None:
    from samples_work import next_result
    from work_tracker_okf.workflow import RouteState, route

    result = next_result(full=False)
    result.route = route(RouteState(type="Bug", work_status="open", phase="design"))
    payload = work.next_payload(result, bundle_root=Path("/bundle"))
    assert payload["on_complete"]["phase"] is None
    assert payload["on_complete"]["requires"] == ["effort"]
    assert {tuple(c["stages"]) for c in payload["path_candidates"]} == {
        ("design", "plan", "execute", "finish"),
        ("design", "execute", "finish"),
    }
    assert len(payload["blocker_kinds"]) == len(payload["blockers"])


def test_next_payload_projects_path_and_all_stage_artifacts() -> None:
    from gw_work.path_report import PathCandidateReport, PathReport, PathRuleRef, StageArtifactReport

    result = next_result(full=True)
    rule = PathRuleRef("short", "/ws/dispatch.yaml", 0)
    result.path = PathReport(("design", "execute", "finish"), "design", "execute", rule, ())
    result.artifacts = (StageArtifactReport("plan", "plan.md", "plan", True, False, Path("/ws/plan.md"), True),)
    payload = work.next_payload(result, bundle_root=BUNDLE)
    assert payload["path"] == {
        "stages": ["design", "execute", "finish"],
        "current": "design",
        "next": "execute",
        "rule": {"name": "short", "source": "/ws/dispatch.yaml", "index": 0},
        "candidates": [],
    }
    assert payload["artifacts"] == {
        "plan": {
            "file": "plan.md",
            "source": "plan",
            "required": True,
            "on_path": False,
            "path": "/ws/plan.md",
            "exists": True,
        },
    }
    result.path = PathReport(None, None, None, None, (PathCandidateReport(("execute", "finish"), rule),))
    assert work.next_payload(result, bundle_root=BUNDLE)["path"] == {
        "stages": None,
        "current": None,
        "next": None,
        "rule": None,
        "candidates": [
            {"stages": ["execute", "finish"], "rule": {"name": "short", "source": "/ws/dispatch.yaml", "index": 0}}
        ],
    }


def test_next_payload_always_has_empty_path_and_artifacts_defaults() -> None:
    from gw_work.commands import NextResult
    from work_tracker_okf.workflow import RouteState, route

    state = RouteState(type="Feature", work_status="resolved", phase="done")
    result = NextResult("work/a", "work/a", state, route(state), None, None, ())
    payload = work.next_payload(result, bundle_root=BUNDLE)
    assert payload["path"] is None
    assert payload["artifacts"] == {}


def _placement_sample() -> SimpleNamespace:
    return SimpleNamespace(
        repo_name="ui",
        repo_root=Path("/ui"),
        branch="feature/x-1a2b3c4d",
        worktree=Path("/ui-wt/x"),
        parent_branch="epic/e",
        parent_worktree=Path("/ui-wt/e"),
        owner_path="work/e",
        slug="x",
    )


def _orchestration_with(placements: dict[str, object]) -> SimpleNamespace:
    dispatch = SimpleNamespace(
        key="work/a#execute",
        slug="work/a",
        phase="execute",
        kind="Feature",
        effort="medium",
        skill="tdd",
        mode="worktree",
        agent="codex",
        model="m",
        reasoning_effort="high",
        merge_target="main",
        auto_merge=True,
        prompt="go",
    )
    return SimpleNamespace(
        path="work/e",
        terminal=False,
        max_parallel=2,
        slots_free=1,
        max_attend=1,
        attend_slots_free=0,
        supervise_merges=False,
        live_finishes=(),
        live=(),
        dispatches=(dispatch,),
        dispatch_repos={dispatch.key: SimpleNamespace(name="code", path=Path("/code"), source="sole")},
        plan=SimpleNamespace(
            finish_targets={},
            dispatch_resolutions={dispatch.key: resolve_dispatch({"stage": "execute", "has_plan": True}, rules=())},
            human_checkpoints={},
            placements=placements,
            loadouts={},
        ),
        advances=(SimpleNamespace(path="work/b", reason="done", mode="return"),),
        blocked=(),
        decisions_owner_path="work/e",
        decisions_ledger_path="ledger",
        open_decisions=(),
        assumed_decisions=(),
        decision_counts={},
        holds=(),
        warnings=(),
        code_repo="/code",
        code_repo_name="code",
        code_repo_source="sole",
    )


def test_orchestrate_payload_placement_block() -> None:
    coded = work.orchestrate_payload(_orchestration_with({"work/a#execute": _placement_sample()}))
    assert coded["dispatches"][0]["placement"] == {
        "repo": {"name": "ui", "path": "/ui"},
        "branch": "feature/x-1a2b3c4d",
        "worktree": "/ui-wt/x",
        "parent_branch": "epic/e",
        "parent_worktree": "/ui-wt/e",
        "owner_path": "work/e",
        "slug": "x",
    }
    assert set(coded["dispatches"][0]["placement"]) == {
        "repo",
        "branch",
        "worktree",
        "parent_branch",
        "parent_worktree",
        "owner_path",
        "slug",
    }
    assert work.orchestrate_payload(_orchestration_with({}))["dispatches"][0]["placement"] is None


def test_orchestrate_payload_has_no_preparations_or_advance_pair() -> None:
    payload = work.orchestrate_payload(_orchestration_with({}))
    assert "preparations" not in payload
    assert payload["advances"] == [{"path": "work/b", "reason": "done", "mode": "return"}]


def test_work_ahead_behind_payload_shape():
    row = AheadBehindRow("work/a", "code", "feature/a-1", "main", None, None, "branch-missing")
    assert work.work_ahead_behind_payload([row]) == {
        "items": [
            {
                "path": "work/a",
                "repo": "code",
                "branch": "feature/a-1",
                "merge_target": "main",
                "ahead": None,
                "behind": None,
                "status": "branch-missing",
            }
        ]
    }
