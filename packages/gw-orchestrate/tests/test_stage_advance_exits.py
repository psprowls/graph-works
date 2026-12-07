"""Characterize the field set every terminal `StageAdvance` exit carries.

The exits are not uniform: some drop `repo_note`, `warnings`, `gate_receipt` or `execute_return` that were already
computed. Setups therefore make those values non-empty wherever the state allows it, so a restructuring that starts
(or stops) carrying one changes a literal here.

The live `return-pending` recovery is pinned elsewhere and not rebuilt, by two tests in `test_execute_return.py`:
`test_exact_published_return_recovers_after_journal_cleanup_crash` and
`test_same_root_return_recovers_exact_landed_publication`.

The `no-transition` case is a `done` item: routing never yields an unrefused plan without a transition, so that arm
of the guard is reachable only together with a refusal.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from _gate_helpers import TODAY, mint_receipt
from conftest import GATE, GateEnv, git
from gw_kernel.testing.transactions import init_git
from gw_kernel.workspace import work_schemas as ws
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_orchestrate import execute_return as returns
from gw_orchestrate import stage_advance
from gw_orchestrate.stage_advance import AdvanceRequest, StageAdvance, run_stage_advance
from gw_pipeline.execute_return import journal_path
from gw_pipeline.mutate import Proposal, apply_proposal
from gw_pipeline.transactions import MutationApplication
from okf_io import load
from work_tracker_okf import decisions as _decisions

SCOPE = ("Redo the returned task",)
_DRIFT_PLAN = "### Task 1\n\n**Files:**\n- Modify: `packages/a/x.py`\n- Test: `packages/b/tests/test_x.py`\n"


def _project(result: StageAdvance, tmp_path: Path) -> dict[str, object]:
    def clean(text: str | None) -> str | None:
        if text is None:
            return None
        text = text.replace(str(tmp_path), "<tmp>").replace("\\", "/")
        return re.sub(r"\b[0-9a-f]{40}\b", "<tree>", re.sub(r"\bret-\d{8}-[0-9a-f]{8}\b", "<return>", text))

    plan = result.outcome.plan
    bypass = result.gate_bypass
    return {
        "refusal": plan.refusal,
        "detail": clean(plan.detail),
        "trigger": plan.trigger,
        "changes": len(plan.changes),
        "written": result.outcome.written,
        "repo_note": clean(result.repo_note),
        "warnings": tuple(clean(warning) for warning in result.warnings),
        "gate_bypass": None
        if bypass is None
        else (bypass.code, bypass.reason, bypass.actor, bypass.decision_id is not None),
        "gate_receipt": result.gate_receipt is not None,
        "execute_return": result.execute_return is not None,
        "results_path": result.results_path is not None,
        "pointer_path": result.pointer_path is not None,
        "application": result.application is not None,
    }


def _run(env: GateEnv, *, before_apply: Callable[[StageAdvance], None] | None = None, **kwargs: object) -> StageAdvance:
    request = AdvanceRequest(env.path, today=TODAY, **kwargs)  # type: ignore[arg-type]
    return run_stage_advance(env.layout, request, before_apply=before_apply)


def _skip(code: str = "no-commits", reason: str = "none expected") -> dict[str, object]:
    return {"skip_gate": code, "skip_reason": reason, "actor": "pat"}


def _edit_page(env: GateEnv, old: str, new: str) -> None:
    page = env.layout.bundle_dir / f"{env.path}.md"
    text = page.read_text(encoding="utf-8")
    assert old in text
    page.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def _unresolved_repo(env: GateEnv, tmp_path: Path) -> dict[str, object]:
    """Two declared repositories, no `repo:` on the item and a cwd in neither, so every advance has a `repo_note`."""
    env.set_manifest(gate=GATE + "  other:\n    path: ../other\n")
    _edit_page(env, "repo: code\n", "")
    return {"cwd": tmp_path}


def _plan_phase(env: GateEnv) -> None:
    env.set_phase("plan")
    plan = env.layout.bundle_dir / env.path / "references" / "02-plan.md"
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text(_DRIFT_PLAN, encoding="utf-8", newline="\n")


def _commit_work(env: GateEnv) -> None:
    (env.repo / "packages/a/y.py").write_text("y", encoding="utf-8", newline="\n")
    git(env.repo, "add", "-A")
    git(env.repo, "commit", "-qm", "work")


def _green(env: GateEnv) -> None:
    _commit_work(env)
    mint_receipt(env, tree=env.tree)


def _malformed_journal(env: GateEnv) -> None:
    journal = journal_path(env.layout, env.path)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("{", encoding="utf-8", newline="\n")


def _return_scope_invalid(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _plan_phase(env)
    return _run(env, return_scope=SCOPE, dry_run=False, **_unresolved_repo(env, tmp_path))


def _return_already_published(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_affects(["gw:workspace"])
    env.set_phase("finish")
    cwd = _unresolved_repo(env, tmp_path)
    # A publication is journaled only when the workspace is its own repository.
    init_git(env.root)
    git(env.root, "config", "core.autocrlf", "false")
    monkeypatch.setattr(returns, "finish_return", lambda *_: None)
    first = _run(env, return_=True, return_scope=SCOPE, dry_run=False, **cwd)
    assert first.application is not None and first.application.ok, first
    assert returns.pending_return(env.layout, env.path) is not None
    return _run(env, return_=True, return_scope=SCOPE, **cwd)


def _return_pending_unrecovered(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _malformed_journal(env)
    return _run(env, return_=True, return_scope=SCOPE, **_unresolved_repo(env, tmp_path))


def _return_pending_on_advance(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _plan_phase(env)
    _malformed_journal(env)
    return _run(env, dry_run=False, **_unresolved_repo(env, tmp_path))


def _return_metadata_invalid(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_phase("finish")
    _edit_page(env, "repo: code\n", "repo: code\nexecute_return:\n  state: active\n")
    return _run(env, return_=True, return_scope=SCOPE, dry_run=False, **_unresolved_repo(env, tmp_path))


def _return_plan_refused(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_phase("finish")
    return _run(env, return_=True, dry_run=False, **_unresolved_repo(env, tmp_path))


def _finish_incomplete(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_phase("finish")
    return _run(env, resolved_in="abc1234", dry_run=False)


def _stale_schema(env: GateEnv) -> None:
    member = "schema/_base.schema.json"
    data = json.loads(ws.packaged_schemas()[member])
    data["properties"].pop("spec_baseline")
    old = (json.dumps(data, indent=2) + "\n").encode("utf-8")
    declarations = ws.declarations_dir_for(env.layout)
    (declarations / member).write_bytes(old)
    digests = {name: hashlib.sha256(body).hexdigest() for name, body in ws.packaged_schemas().items()}
    digests[member] = hashlib.sha256(old).hexdigest()
    (declarations / ws.PROVENANCE_RELATIVE).write_bytes(ws.render_provenance(digests))


def _schema_drift(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _plan_phase(env)
    _stale_schema(env)
    return _run(env, dry_run=False, **_unresolved_repo(env, tmp_path))


def _routed_refusal(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _plan_phase(env)
    return _run(env, expected_phase="design", dry_run=False, **_unresolved_repo(env, tmp_path))


def _bypass_blank_reason(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _plan_phase(env)
    return _run(env, dry_run=False, **_skip(reason=" "), **_unresolved_repo(env, tmp_path))


def _bypass_invalid_code(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_phase("design")
    design = env.layout.bundle_dir / env.path / "references" / "01-design.md"
    design.parent.mkdir(parents=True, exist_ok=True)
    design.write_text("# Design\n", encoding="utf-8", newline="\n")
    _edit_page(env, "owner: someone\n", "owner: someone\neffort: medium\n")
    return _run(env, dry_run=False, **_skip("finish-incomplete"), **_unresolved_repo(env, tmp_path))


def _no_transition(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_status("resolved")
    env.set_phase("done")
    return _run(env, dry_run=False, **_unresolved_repo(env, tmp_path))


def _bypass_unused_no_gate(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _plan_phase(env)
    return _run(env, dry_run=False, **_skip(), **_unresolved_repo(env, tmp_path))


def _commit_gate_refusal(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    return _run(env, dry_run=False)


def _commit_gate_refusal_no_repo(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    return _run(env, dry_run=False, **_unresolved_repo(env, tmp_path))


def _receipt_refusal_under_bypass(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    return _run(env, dry_run=False, **_skip())


def _bypass_unused_after_pass(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _green(env)
    return _run(env, dry_run=False, **_skip())


def _bypass_mismatch(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    (env.repo / "packages/a/left.py").write_text("left", encoding="utf-8", newline="\n")
    return _run(env, dry_run=False, **_skip())


def _returned_evidence_missing(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_phase("finish")
    returned = _run(env, return_=True, return_scope=SCOPE, dry_run=False)
    assert returned.application is not None and returned.application.ok, returned
    record = load(env.layout.bundle_dir / f"{env.path}.md").fm_data()["execute_return"]
    (env.layout.bundle_dir / record["coverage"].lstrip("/")).unlink()
    _green(env)
    return _run(env, dry_run=False)


def _dry_run_with_bypass(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    mint_receipt(env, tree=env.tree)
    return _run(env, **_skip())


def _dry_run_passing_gate(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _green(env)
    return _run(env)


def _dry_run_plan_to_execute(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _plan_phase(env)
    return _run(env, **_unresolved_repo(env, tmp_path))


def _live_execute_to_finish(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _green(env)
    return _run(env, dry_run=False)


def _live_dispatch(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_status("open")
    _edit_page(env, "phase: execute\n", "")
    return _run(env, effort="medium", dry_run=False)


def _dry_run_return(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_phase("finish")
    return _run(env, return_=True, return_scope=SCOPE, **_unresolved_repo(env, tmp_path))


def _bypass_unused_on_return(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_phase("finish")
    return _run(env, return_=True, return_scope=SCOPE, dry_run=False, **_skip(), **_unresolved_repo(env, tmp_path))


def _live_return(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_phase("finish")
    return _run(env, return_=True, return_scope=SCOPE, dry_run=False, **_unresolved_repo(env, tmp_path))


def _bypass_unrecorded(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    mint_receipt(env, tree=env.tree)
    monkeypatch.setattr(
        _decisions,
        "plan_append",
        lambda ledger, **_kw: _decisions.plan_refusal(ledger, "answer-required", "forced"),
    )
    return _run(env, dry_run=False, **_skip())


def _unreadable_coverage(env: GateEnv) -> None:
    """The one gate-stage warning a bypassed advance can carry: its verdict has neither note nor receipt."""
    coverage = env.layout.bundle_dir / env.path / "references" / "03-execute-coverage.md"
    coverage.parent.mkdir(parents=True, exist_ok=True)
    coverage.write_bytes(b"\xff")


def _refused_apply(env: GateEnv, **kwargs: object) -> StageAdvance:
    """A live advance whose apply refuses: the schemas go stale after the preflight check."""
    result = _run(env, dry_run=False, before_apply=lambda _candidate: _stale_schema(env), **kwargs)
    assert result.application is not None and not result.application.ok, result
    return result


def _live_bypass(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    mint_receipt(env, tree=env.tree)
    _unreadable_coverage(env)
    result = _run(env, dry_run=False, **_skip())
    assert result.application is not None and result.application.ok, result
    return result


def _live_apply_refused(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    mint_receipt(env, tree=env.tree)
    _unreadable_coverage(env)
    return _refused_apply(env, **_skip())


def _live_apply_refused_passing_gate(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    _green(env)
    return _refused_apply(env)


def _live_dispatch_apply_refused(env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageAdvance:
    env.set_status("open")
    _edit_page(env, "phase: execute\n", "")
    return _refused_apply(env, effort="medium")


Case = Callable[[GateEnv, Path, pytest.MonkeyPatch], StageAdvance]

CASES: dict[str, Case] = {
    "return-scope-invalid": _return_scope_invalid,
    "return-already-published": _return_already_published,
    "return-pending-unrecovered": _return_pending_unrecovered,
    "return-pending-on-advance": _return_pending_on_advance,
    "return-metadata-invalid": _return_metadata_invalid,
    "return-plan-refused": _return_plan_refused,
    "finish-incomplete": _finish_incomplete,
    "schema-drift": _schema_drift,
    "routed-refusal": _routed_refusal,
    "gate-bypass-invalid-blank-reason": _bypass_blank_reason,
    "gate-bypass-invalid-code": _bypass_invalid_code,
    "no-transition": _no_transition,
    "gate-bypass-unused-no-gate": _bypass_unused_no_gate,
    "commit-gate-refusal": _commit_gate_refusal,
    "commit-gate-refusal-no-repo": _commit_gate_refusal_no_repo,
    "receipt-refusal-under-commit-bypass": _receipt_refusal_under_bypass,
    "gate-bypass-unused-after-pass": _bypass_unused_after_pass,
    "gate-bypass-mismatch": _bypass_mismatch,
    "returned-execute-evidence-missing": _returned_evidence_missing,
    "dry-run-preview-with-bypass": _dry_run_with_bypass,
    "dry-run-preview-passing-gate": _dry_run_passing_gate,
    "dry-run-plan-to-execute": _dry_run_plan_to_execute,
    "dry-run-return": _dry_run_return,
    "gate-bypass-unused-on-return": _bypass_unused_on_return,
    "live-return": _live_return,
    "live-execute-to-finish": _live_execute_to_finish,
    "live-dispatch": _live_dispatch,
    "gate-bypass-unrecorded": _bypass_unrecorded,
    "live-bypass": _live_bypass,
    "live-apply-refused": _live_apply_refused,
    "live-apply-refused-passing-gate": _live_apply_refused_passing_gate,
    "live-dispatch-apply-refused": _live_dispatch_apply_refused,
}

_REPO_NOTE = (
    "<tmp>/workspace/workspace.yaml: 2 repositories declared and <tmp> is in none of them, so no code repo was resolved"
)
_DRIFT_WARNING = (
    "affects drift: the plan names 1 path(s) outside `affects`: packages/b/tests/test_x.py. "
    "Suggested widening: packages/b/tests"
)
_RECEIPT_NOTE = "gate receipt: work/feature-a run 20260928T120000Z-00000000"
_EXECUTE_ROUTE = "execute stage via the test-driven path (no plan)"
_COVERAGE_WARNING = (
    "finish_obligations: coverage unreadable: 'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"
)


def _exit(refusal: str | None, detail: str, **carried: object) -> dict[str, object]:
    """One exit's full projection: every field not named in *carried* is empty."""
    empty: dict[str, object] = {
        "trigger": None,
        "changes": 0,
        "written": False,
        "repo_note": None,
        "warnings": (),
        "gate_bypass": None,
        "gate_receipt": False,
        "execute_return": False,
        "results_path": False,
        "pointer_path": False,
        "application": False,
    }
    assert carried.keys() <= empty.keys()
    return {"refusal": refusal, "detail": detail, **empty, **carried}


EXPECTED: dict[str, dict[str, object]] = {
    "return-scope-invalid": _exit("return-scope-invalid", "--return-scope needs --return"),
    "return-already-published": _exit(None, "return already published"),
    "return-pending-unrecovered": _exit("return-pending", "pending return publication needs inspection"),
    "return-pending-on-advance": _exit("return-pending", "pending return needs inspection before advancing"),
    "return-metadata-invalid": _exit("return-metadata-invalid", "repair malformed execute_return"),
    "return-plan-refused": _exit(
        "return-scope-required",
        'no coverage obligations to return; name the work with --return-scope "<what execute must do>" (repeatable)',
    ),
    "finish-incomplete": _exit("finish-incomplete", "code: incomplete integration into main (no receipt entry)"),
    "schema-drift": _exit(
        "schema-drift",
        "installed work schemas differ from the packaged ones: .gw/schema/_base.schema.json (recognized: an earlier "
        "packaged version) \u2014 preview recovery with: gw config sync --schemas --workspace <tmp>/workspace",
        repo_note=_REPO_NOTE,
    ),
    "routed-refusal": _exit("phase-mismatch", "expected phase 'design'; observed phase 'plan'", repo_note=_REPO_NOTE),
    "gate-bypass-invalid-blank-reason": _exit(
        "gate-bypass-invalid",
        "--skip-gate needs a nonempty --reason and --actor",
        repo_note=_REPO_NOTE,
        warnings=(_DRIFT_WARNING,),
    ),
    "gate-bypass-invalid-code": _exit(
        "gate-bypass-invalid",
        "'finish-incomplete' is not a bypassable gate code; one of ['git-unavailable', 'no-affects', "
        "'no-affects-touched', 'no-commits', 'no-gate-configured', 'no-gate-receipt', 'no-repo', 'range-unreadable', "
        "'uncommitted-work', 'units-command-failed', 'units-invalid', 'worktree-missing']",
        repo_note=_REPO_NOTE,
        warnings=("spec baseline: no code sha resolvable; landed-since will be unavailable",),
    ),
    "no-transition": _exit(
        "blocked", "phase=done: nothing to dispatch; archive once the item ages out", repo_note=_REPO_NOTE
    ),
    "gate-bypass-unused-no-gate": _exit(
        "gate-bypass-unused",
        "no execute -> finish gate runs on this advance",
        repo_note=_REPO_NOTE,
        warnings=(_DRIFT_WARNING,),
    ),
    "commit-gate-refusal": _exit(
        "no-commits", "the execute stage recorded no commits of its own touching `affects` beyond main"
    ),
    "commit-gate-refusal-no-repo": _exit(
        "no-repo", f"no code repository resolved for work/feature-a ({_REPO_NOTE})", repo_note=_REPO_NOTE
    ),
    "receipt-refusal-under-commit-bypass": _exit(
        "no-gate-receipt",
        "no green `true` receipt for tree <tree> in code; run `gw work gate run work/feature-a` then "
        "`gw work gate wait work/feature-a`",
    ),
    "gate-bypass-unused-after-pass": _exit("gate-bypass-unused", "the gate passed; there is nothing to bypass"),
    "gate-bypass-mismatch": _exit(
        "gate-bypass-mismatch",
        "the gate refused uncommitted-work (the execute stage left uncommitted changes under `affects`: "
        "packages/a/left.py -- commit them (or stash what does not belong to this item), then advance again); "
        "--skip-gate no-commits bypasses only that code",
    ),
    "returned-execute-evidence-missing": _exit(
        "return-evidence-missing", "coverage has no `## Returned scope <return>` section", gate_receipt=True
    ),
    "dry-run-preview-with-bypass": _exit(
        None,
        _EXECUTE_ROUTE,
        trigger="complete",
        changes=2,
        gate_bypass=("no-commits", "none expected", "pat", False),
    ),
    "dry-run-preview-passing-gate": _exit(
        None, _EXECUTE_ROUTE, trigger="complete", changes=2, warnings=(_RECEIPT_NOTE,), gate_receipt=True
    ),
    "dry-run-plan-to-execute": _exit(
        None,
        "Feature at plan stage",
        trigger="complete",
        changes=3,
        repo_note=_REPO_NOTE,
        warnings=(_DRIFT_WARNING,),
    ),
    "dry-run-return": _exit(
        None, "Feature at finish stage", trigger="return", changes=2, repo_note=_REPO_NOTE, execute_return=True
    ),
    "gate-bypass-unused-on-return": _exit(
        "gate-bypass-unused",
        "no execute -> finish gate runs on this advance",
        repo_note=_REPO_NOTE,
        execute_return=True,
    ),
    "live-return": _exit(
        None,
        "Feature at finish stage",
        trigger="return",
        changes=2,
        written=True,
        repo_note=_REPO_NOTE,
        execute_return=True,
        application=True,
    ),
    "live-execute-to-finish": _exit(
        None,
        _EXECUTE_ROUTE,
        trigger="complete",
        changes=2,
        written=True,
        warnings=(_RECEIPT_NOTE,),
        gate_receipt=True,
        results_path=True,
        application=True,
    ),
    "live-dispatch": _exit(
        None,
        "Feature entering the pipeline at design",
        trigger="dispatch",
        changes=3,
        written=True,
        pointer_path=True,
        application=True,
    ),
    "gate-bypass-unrecorded": _exit("gate-bypass-unrecorded", "the bypass could not be recorded: forced"),
    "live-bypass": _exit(
        None,
        _EXECUTE_ROUTE,
        trigger="complete",
        changes=2,
        written=True,
        warnings=(_COVERAGE_WARNING,),
        gate_bypass=("no-commits", "none expected", "pat", True),
        results_path=True,
        application=True,
    ),
    "live-apply-refused": _exit(
        None, _EXECUTE_ROUTE, trigger="complete", changes=2, warnings=(_COVERAGE_WARNING,), application=True
    ),
    "live-apply-refused-passing-gate": _exit(
        None,
        _EXECUTE_ROUTE,
        trigger="complete",
        changes=2,
        warnings=(_RECEIPT_NOTE,),
        gate_receipt=True,
        application=True,
    ),
    "live-dispatch-apply-refused": _exit(
        None, "Feature entering the pipeline at design", trigger="dispatch", changes=3, application=True
    ),
}


@pytest.mark.parametrize("case", list(CASES))
def test_every_exit_keeps_its_field_set(
    case: str, env: GateEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = CASES[case](env, tmp_path, monkeypatch)
    assert _project(result, tmp_path) == EXPECTED[case]


def test_before_apply_sees_the_candidate_before_gate_bypass_validation(env: GateEnv) -> None:
    seen: list[StageAdvance] = []
    result = _run(env, dry_run=False, before_apply=seen.append, **_skip(reason=""))
    [candidate] = seen
    assert candidate.outcome.plan.refusal is None
    assert candidate.application is None
    assert result.outcome.plan.refusal == "gate-bypass-invalid"


def test_advance_request_defaults_to_a_dry_run() -> None:
    request = AdvanceRequest("work/a", TODAY)
    assert request.dry_run is True
    assert request.return_scope == ()


def test_live_return_preview_never_calls_before_apply(env: GateEnv) -> None:
    env.set_phase("finish")
    seen: list[StageAdvance] = []
    result = _run(env, return_=True, return_scope=SCOPE, dry_run=False, before_apply=seen.append)
    assert result.application is not None and result.application.ok, result
    assert len(seen) == 1


@pytest.mark.parametrize("explicit", [False, True])
def test_live_advance_publishes_through_apply_proposal(
    explicit: bool, env: GateEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit `repo=` resolves no declarations, so validation gets no roots; otherwise the engine reads them."""
    env.set_phase("design")
    design = env.layout.bundle_dir / env.path / "references" / "01-design.md"
    design.parent.mkdir(parents=True, exist_ok=True)
    design.write_text("# Design\n", encoding="utf-8", newline="\n")
    proposals: list[Proposal] = []

    def spy(layout: WorkspaceLayout, proposal: Proposal) -> MutationApplication:
        proposals.append(proposal)
        return apply_proposal(layout, proposal)

    monkeypatch.setattr(stage_advance, "apply_proposal", spy)
    result = _run(env, effort="medium", dry_run=False, repo=env.main if explicit else None)
    assert result.application is not None and result.application.ok, result
    [proposal] = proposals
    assert proposal.repo_roots == (() if explicit else None)
    assert proposal.repo_root is not None and proposal.repo_root.resolve() == env.main.resolve()
    assert proposal.commit is not None and proposal.commit.subject.startswith("workspace: advance ")


def test_advance_is_a_driver_over_named_steps() -> None:
    tree = ast.parse(Path(stage_advance.__file__).read_text(encoding="utf-8"))
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    for name in ("_resolve", "_route", "_gate", "_compose", "_publish"):
        assert name in functions, f"{name} is not a module-level function"
        args = functions[name].args
        assert len(args.posonlyargs) + len(args.args) <= 5 and args.vararg is None, name
    statements = [node for node in ast.walk(functions["_advance"]) if isinstance(node, ast.stmt)]
    assert len(statements) - 1 <= 20  # the walk counts the `def` itself
