"""Explicit path-native JSON projections and stream helpers."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import typer
from gw_cli import exit_codes, json_output
from gw_cli.work_cli import rendering
from gw_wire import work as wire_work
from gw_wire.outcome import Outcome, Verdict


@pytest.fixture(autouse=True)
def _json_mode_default() -> object:
    """`fail()` reads `_JSON_MODE`/`_COMMAND_NAME`, which Click's own
    `--json` parsing sets -- these unit tests call `fail()` directly, so set
    a default the way a non-`--json` invocation would, and reset both after
    so a test run alongside CLI-level tests (which do set `_COMMAND_NAME`
    through a real invocation) cannot leak into this file's assertions."""
    mode_token = json_output._JSON_MODE.set(False)
    name_token = json_output._COMMAND_NAME.set("")
    yield
    json_output._JSON_MODE.reset(mode_token)
    json_output._COMMAND_NAME.reset(name_token)


def test_split_csv_trims_and_drops_empty_fragments() -> None:
    assert rendering.split_csv(" a, ,b,, ") == ["a", "b"]


def test_fail_writes_only_to_stderr_and_carries_the_code(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(typer.Exit) as caught:
        rendering.fail("nope", reason="unresolved", code=exit_codes.AMBIGUOUS)
    captured = capsys.readouterr()
    assert caught.value.exit_code == exit_codes.AMBIGUOUS
    assert captured.out == "" and "nope" in captured.err


def test_fail_emits_the_envelope_on_stdout_in_json_mode(capsys: pytest.CaptureFixture[str]) -> None:
    json_output._JSON_MODE.set(True)
    with pytest.raises(typer.Exit) as caught:
        rendering.fail("nope", reason="unresolved", code=exit_codes.AMBIGUOUS, payload={"a": 1})
    captured = capsys.readouterr()
    doc = json.loads(captured.out)
    assert set(doc) == {"error"}
    assert doc["error"] == {
        "command": "",
        "reason": "unresolved",
        "message": "nope",
        "exit_code": exit_codes.AMBIGUOUS,
        "payload": {"a": 1},
    }
    assert caught.value.exit_code == exit_codes.AMBIGUOUS
    assert captured.err == ""


def test_fail_rejects_a_reason_outside_the_closed_vocabulary() -> None:
    json_output._JSON_MODE.set(True)
    with pytest.raises(AssertionError):
        rendering.fail("nope", reason="not-a-real-reason")  # type: ignore[arg-type]


def test_fail_asserts_when_json_mode_was_never_declared() -> None:
    json_output._JSON_MODE.set(None)
    with pytest.raises(AssertionError, match="json_option"):
        rendering.fail("nope", reason="usage")


def test_render_next_uses_path_and_work_status(capsys: pytest.CaptureFixture[str]) -> None:
    payload = {
        "selected_path": "work/feature-a",
        "kind": "Feature",
        "work_status": "open",
        "phase": "design",
        "normalized": None,
        "commits": [],
        "descent": None,
        "dispatch": None,
        "action": None,
        "artifact": None,
        "guidance": [],
        "guidance_warnings": [],
        "guidance_file": None,
        "guidance_judged": None,
        "guidance_reused": None,
        "repository_notes": [],
        "blockers": [],
        "carried_context": {"slots": {}, "warnings": []},
    }
    rendering.render_next(SimpleNamespace(warnings=(), guidance=None), payload)
    out = capsys.readouterr().out
    assert "work/feature-a: kind=Feature work_status=open" in out
    assert "  guidance: none\n" in out
    assert "  carried context: none\n" in out


def test_render_commit_handles_missing_sha_and_silent_skips(capsys: pytest.CaptureFixture[str]) -> None:
    rendering.render_commit({"status": "committed", "sha": None, "subject": "workspace: item", "reason": None})
    rendering.render_commit({"status": "skipped", "sha": None, "subject": "workspace: item", "reason": "disabled"})
    rendering.render_commit({"status": "failed", "sha": None, "subject": "workspace: item", "reason": "hook-failed"})
    captured = capsys.readouterr()
    assert captured.out == "[ok] committed unknown workspace: item\n"
    assert captured.err == ""


def test_render_next_guidance_line_when_assembled_but_not_written(capsys: pytest.CaptureFixture[str]) -> None:
    entry = {"path": "/adrs/x.md", "id": "D1", "kind": "claim", "why": "w", "tokens": 5, "score": None}
    payload = {
        "selected_path": "work/feature-a",
        "kind": "Feature",
        "work_status": "open",
        "phase": "design",
        "normalized": None,
        "commits": [],
        "descent": None,
        "dispatch": None,
        "action": None,
        "artifact": None,
        "guidance": [entry, entry],
        "guidance_warnings": [],
        "guidance_file": None,
        "guidance_judged": None,
        "guidance_reused": None,
        "repository_notes": [],
        "blockers": [],
        "carried_context": {"slots": {}, "warnings": []},
    }
    rendering.render_next(SimpleNamespace(warnings=(), guidance=SimpleNamespace(tokens=12)), payload)
    assert "  guidance: 2 selected (not judged), 12 tokens → not written\n" in capsys.readouterr().out


def test_render_next_prints_repository_notes_after_warnings(capsys: pytest.CaptureFixture[str]) -> None:
    payload = {
        "selected_path": "work/feature-a",
        "kind": "Feature",
        "work_status": "open",
        "phase": "plan",
        "normalized": [],
        "commits": [],
        "descent": None,
        "dispatch": None,
        "action": None,
        "artifact": None,
        "guidance": [],
        "guidance_warnings": ["no graph"],
        "guidance_file": None,
        "guidance_judged": None,
        "guidance_reused": None,
        "repository_notes": ["repository demo: advance pin"],
        "carried_context": {"slots": {}, "warnings": []},
        "blockers": [],
    }
    rendering.render_next(SimpleNamespace(warnings=(), guidance=None), payload)
    captured = capsys.readouterr()
    assert "no graph" in captured.err
    assert "  note: repository demo: advance pin\n" in captured.out


def test_render_status_uses_path_keyed_resume(capsys: pytest.CaptureFixture[str]) -> None:
    rendering.render_status(
        {
            "total": 1,
            "by_work_status": {"open": 1},
            "by_type": {"Feature": 1},
            "by_phase": {},
            "not_started": 2,
            "children": {},
            "resume": {"primary": {"path": "work/feature-a", "title": "A"}, "alternatives": []},
        }
    )
    output = capsys.readouterr().out
    assert "  by phase: -\n  not started: 2\n" in output
    assert "resume: work/feature-a" in output


def test_render_decision_names_owner_and_request(capsys: pytest.CaptureFixture[str]) -> None:
    payload = {
        "owner_path": "work/epic-e",
        "requested_path": "work/epic-e/children/feature-a",
        "entry": {"id": "D-001", "status": "open"},
        "superseded": None,
        "warnings": [],
    }
    rendering.render_decision_write(payload, "appended")
    assert "work/epic-e (requested work/epic-e/children/feature-a)" in capsys.readouterr().out


def test_dense_human_renderers_cover_every_optional_group(capsys: pytest.CaptureFixture[str]) -> None:
    rendering.echo_wrapped("  blocked: ", "first\n second")
    rendering.render_next(
        SimpleNamespace(warnings=("careful",), guidance=SimpleNamespace(tokens=2870)),
        {
            "normalized": [{"path": "work/a", "source_id": "design", "resource": "/work/a/references/01-design.md"}],
            "commits": [],
            "selected_path": "work/a",
            "kind": "Feature",
            "work_status": "open",
            "phase": "design",
            "descent": {"path": ["work/e", "work/a"]},
            "dispatch": None,
            "action": {"skill": "superpowers:brainstorming", "reason": "design"},
            "artifact": {"path": "/tmp/01-design.md"},
            "guidance": [{"path": "/adrs/x.md", "id": "D1", "kind": "claim", "why": "w", "tokens": 5}],
            "guidance_warnings": ["no graph"],
            "guidance_file": "/tmp/guidance-design.md",
            "guidance_judged": False,
            "guidance_reused": False,
            "repository_notes": [],
            "carried_context": {"slots": {}, "warnings": []},
            "blockers": ["one\ntwo"],
        },
    )
    rendering.render_advance(
        {
            "path": "work/a",
            "phase": "execute",
            "work_status": "in-progress",
            "changes": {"phase": ["plan", "execute"]},
            "stamped": {"plan": "/work/a/references/02-plan.md"},
            "results_path": "/tmp/results.md",
            "blockers": ["wait"],
            "repo_note": "partial",
        }
    )
    rendering.render_status(
        {
            "total": 2,
            "by_work_status": {"open": 2},
            "by_type": {"Feature": 2},
            "by_phase": {"design": 2},
            "not_started": 2,
            "children": {"work/e": {"terminal": 1, "total": 2}},
            "resume": {
                "primary": {"path": "work/a", "title": "A"},
                "alternatives": [{"path": "work/b", "title": "B"}],
            },
        }
    )
    rendering.render_lint(
        SimpleNamespace(
            findings=(
                SimpleNamespace(severity="warn", code="w", message="warning"),
                SimpleNamespace(severity="error", code="e", message="error"),
            )
        )
    )
    decision = {"id": "D-001", "status": "answered", "question": "Why?"}
    rendering.render_decision_write(
        {
            "owner_path": "work/e",
            "requested_path": "work/c",
            "entry": decision,
            "superseded": "D-000",
            "follow_up": {"path": "work/t", "page_path": "/tmp/t.md"},
        },
        "appended",
    )
    rendering.render_decision_list(
        {
            "owner_path": "work/e",
            "requested_path": "work/c",
            "ledger_path": "/tmp/ledger.md",
            "entries": [decision, {"id": "D-002", "status": None, "question": ""}],
            "counts": {"answered": 1},
        }
    )
    rendering.render_orchestrate(
        {
            "path": "work/e",
            "terminal": False,
            "slots_free": 1,
            "max_parallel": 2,
            "max_attend": 1,
            "attend_slots_free": 0,
            "supervise_merges": False,
            "dispatches": [
                {
                    "key": "work/a#execute",
                    "skill": "tdd",
                    "mode": "worktree",
                    "agent": "codex",
                    "reasoning_effort": None,
                    "provenance": {},
                    "model": "m",
                    "placement": {"branch": "feature/x-1a2b3c4d", "worktree": "/wt/code/feature/x-1a2b3c4d"},
                    "loadout": None,
                }
            ],
            "advances": [{"path": "work/a", "reason": "ready", "mode": "advance"}],
            "blocked": [{"path": "work/b", "kind": "dependency", "reason": "one\ntwo"}],
            "decisions": {"open": [decision]},
            "holds": [],
            "warnings": ["partial"],
        }
    )
    rendering.render_reconcile(
        {
            "path": "work/a",
            "owner_path": "work/e",
            "spec_path": "/tmp/spec.md",
            "spec_anchor_commit": "abc",
            "anchor_source": "history",
            "commit_range": "abc..HEAD",
            "touched_paths": ["packages/a"],
            "landed_siblings": [{"path": "work/b", "resolved_in": "def"}],
            "commits_since": [{"sha": "123456789", "subject": "change"}],
            "cited_decisions": [decision],
            "contradictions": [decision],
            "has_open_decision": True,
            "diff_command": "git diff",
            "warnings": ["partial"],
        }
    )
    captured = capsys.readouterr()
    header = next(line for line in captured.out.splitlines() if line.startswith("work/e: terminal="))
    assert "slots_free=1/2 attend_slots_free=0/1" in header
    assert "feature/x-1a2b3c4d @ /wt/code/feature/x-1a2b3c4d\n" in captured.out
    assert "workspace-prepare" not in captured.out
    assert "CONTRADICTION" in captured.out
    assert "partial" in captured.err
    assert "  guidance: 1 selected (not judged), 2,870 tokens → /tmp/guidance-design.md\n" in captured.out
    assert "no graph" in captured.err


def test_fail_preserves_an_explicit_cause(capsys: pytest.CaptureFixture[str]) -> None:
    cause = ValueError("root")
    with pytest.raises(typer.Exit) as caught:
        rendering.fail("bad", reason="io", cause=cause)
    assert caught.value.__cause__ is cause
    assert "bad" in capsys.readouterr().err


def test_render_orchestrate_prints_supervise_merges_only_when_true(
    capsys: pytest.CaptureFixture[str],
) -> None:
    payload = {
        "path": "work/e",
        "terminal": False,
        "slots_free": 1,
        "max_parallel": 2,
        "max_attend": 1,
        "attend_slots_free": 0,
        "supervise_merges": False,
        "dispatches": [],
        "advances": [],
        "blocked": [],
        "decisions": {"open": []},
        "holds": [],
        "warnings": [],
    }
    rendering.render_orchestrate(payload)
    assert "supervise_merges" not in capsys.readouterr().out

    rendering.render_orchestrate({**payload, "supervise_merges": True})
    assert "supervise_merges=True" in capsys.readouterr().out


def test_render_orchestrate_prints_holds(capsys: pytest.CaptureFixture[str]) -> None:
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
    payload = wire_work.orchestrate_payload(result)
    rendering.render_orchestrate(payload)
    assert "  hold work/f D-004 (park at execute): resume?" in capsys.readouterr().out


def test_decision_list_shows_the_hold_shape(capsys: pytest.CaptureFixture[str]) -> None:
    rendering.render_decision_list(
        {
            "owner_path": "work/f",
            "requested_path": "work/f",
            "ledger_path": "l",
            "counts": {"open": 2},
            "entries": [
                {"id": "D-001", "status": "open", "question": "q", "hold": "skip", "phase": "plan"},
                {"id": "D-002", "status": "open", "question": "r", "hold": None, "phase": None},
            ],
        }
    )
    out = capsys.readouterr().out
    assert "  D-001  open  [skip at plan] — q" in out
    assert "  D-002  open — r" in out


def _next_payload(carried: dict[str, object]) -> dict[str, object]:
    return {
        "selected_path": "work/feature-a",
        "kind": "Feature",
        "work_status": "open",
        "phase": "plan",
        "normalized": None,
        "commits": [],
        "descent": None,
        "dispatch": None,
        "action": None,
        "artifact": None,
        "guidance": [],
        "guidance_warnings": [],
        "guidance_file": None,
        "guidance_judged": None,
        "guidance_reused": None,
        "repository_notes": [],
        "blockers": [],
        "carried_context": carried,
    }


def test_render_next_reports_carried_context_slots_with_content(capsys: pytest.CaptureFixture[str]) -> None:
    carried = {
        "slots": {
            "landed_since": {"title": "Landed since your design", "lines": ["- a", "- b"], "data": {}, "warnings": []},
            "empty": {"title": "Empty", "lines": [], "data": {}, "warnings": []},
        },
        "warnings": [],
    }
    rendering.render_next(SimpleNamespace(warnings=(), guidance=None), _next_payload(carried))
    out = capsys.readouterr().out
    assert "  carried context: 1 slot(s) with content\n    Landed since your design: 2 line(s)\n" in out
    assert "Empty:" not in out


def test_render_next_carried_context_none_and_warnings_pass_through(capsys: pytest.CaptureFixture[str]) -> None:
    carried = {
        "slots": {
            "landed_since": {"title": "T", "lines": [], "data": {}, "warnings": ["landed_since: unavailable: x"]}
        },
        "warnings": ["frame note"],
    }
    rendering.render_next(SimpleNamespace(warnings=(), guidance=None), _next_payload(carried))
    captured = capsys.readouterr()
    assert "  carried context: none\n" in captured.out
    assert "landed_since: unavailable: x" in captured.err and "frame note" in captured.err


def test_render_orchestrate_prints_branch_at_worktree(capsys: pytest.CaptureFixture[str]) -> None:
    def payload(placement: dict[str, str] | None) -> dict[str, object]:
        return {
            "path": "work/e",
            "terminal": False,
            "slots_free": 1,
            "max_parallel": 2,
            "max_attend": 1,
            "attend_slots_free": 0,
            "supervise_merges": False,
            "dispatches": [
                {
                    "key": "work/a#execute",
                    "skill": "tdd",
                    "mode": "worktree",
                    "agent": "codex",
                    "reasoning_effort": None,
                    "provenance": {},
                    "model": "m",
                    "placement": placement,
                    "loadout": None,
                }
            ],
            "advances": [],
            "blocked": [],
            "decisions": {"open": []},
            "holds": [],
            "warnings": [],
        }

    rendering.render_orchestrate(
        payload({"branch": "feature/x-1a2b3c4d", "worktree": "/w/worktrees/code/feature/x-1a2b3c4d"})
    )
    assert "feature/x-1a2b3c4d @ /w/worktrees/code/feature/x-1a2b3c4d" in capsys.readouterr().out
    rendering.render_orchestrate(payload(None))
    assert "model=m workspace\n" in capsys.readouterr().out


def test_render_migrate_placement_lists_rows_blockers_and_orphans(capsys: pytest.CaptureFixture[str]) -> None:
    payload: dict[str, object] = {
        "nothing_to_migrate": False,
        "mode": "plan",
        "strips": ["work/a"],
        "rows": [{"action": "adopt", "repo": "code", "worktree": "/wt/a", "branch": "feature/a", "reason": None}],
        "blockers": [
            {
                "item": "work/b",
                "legacy_branch": "psprowls/b",
                "computed_branch": "feature/b",
                "commands": ["git branch -m psprowls/b feature/b"],
            }
        ],
        "orphans": [{"repo": "code", "branch": "stale/c"}],
        "workspace_stamps": [{"item": "work/d", "worktree": "/ws/d", "branch": "ws/d", "ahead": 2}],
    }
    rendering.render_migrate_placement(payload)
    out = capsys.readouterr().out
    assert "migrate-placement plan: 1 pages carry retired keys" in out
    assert "  adopt code /wt/a (-)" in out
    assert "blocker work/b: psprowls/b != feature/b\n    git branch -m psprowls/b feature/b" in out
    assert "orphan code stale/c" in out
    assert "legacy workspace placement work/d: worktree /ws/d, branch ws/d, 2 commits ahead of main" in out
    assert out.endswith("re-run with --apply to migrate\n")
    rendering.render_migrate_placement(
        {**payload, "mode": "apply", "rows": [], "blockers": [], "orphans": [], "workspace_stamps": []}
    )
    assert capsys.readouterr().out == "migrate-placement applied: 1 pages carry retired keys\n"
    rendering.render_migrate_placement({**payload, "nothing_to_migrate": True})
    assert capsys.readouterr().out == "nothing to migrate\n"


def test_check_returns_on_ok(capsys: pytest.CaptureFixture[str]) -> None:
    rendering.check(Outcome(None, ()), {}, refused="x")
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_check_incomplete_apply_warns_each_failure_then_fails(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(typer.Exit) as caught:
        rendering.check(
            Outcome("incomplete-apply", ("first-failure", "second-failure")),
            {},
            refused="r",
            incomplete_apply="the-message",
        )
    assert caught.value.exit_code == exit_codes.GENERIC
    err = capsys.readouterr().err
    assert err.index("[warn] first-failure") < err.index("[warn] second-failure") < err.index("the-message")


def test_check_callable_message_receives_payload(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(typer.Exit):
        rendering.check(Outcome("refused", ()), {"x": "from-the-payload"}, refused=lambda p: p["x"])
    assert "from-the-payload" in capsys.readouterr().err


def test_check_passes_code() -> None:
    with pytest.raises(typer.Exit) as caught:
        rendering.check(Outcome("refused", ()), {}, refused="r", code=7)
    assert caught.value.exit_code == 7


def test_check_without_a_message_for_the_verdict_is_an_assertion() -> None:
    with pytest.raises(AssertionError, match="no message for conflict"):
        rendering.check(Outcome("conflict", ()), {}, refused="r")


def test_check_warn_failures_false_prints_only_the_message(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(typer.Exit):
        rendering.check(
            Outcome("incomplete-apply", ("hidden-failure",)),
            {},
            refused="r",
            incomplete_apply="the-message",
            warn_failures=False,
        )
    err = capsys.readouterr().err
    assert "the-message" in err and "hidden-failure" not in err


@pytest.mark.parametrize("verdict", ["conflict", "refused", "incomplete-apply", "incomplete"])
def test_check_envelope_reason_is_the_verdict(verdict: Verdict, capsys: pytest.CaptureFixture[str]) -> None:
    json_output._JSON_MODE.set(True)
    with pytest.raises(typer.Exit):
        rendering.check(
            Outcome(verdict, ()),
            {"a": 1},
            refused="refused-message",
            incomplete_apply="incomplete-apply-message",
            conflict="conflict-message",
            incomplete="incomplete-message",
        )
    error = json.loads(capsys.readouterr().out)["error"]
    assert (error["reason"], error["message"], error["payload"]) == (verdict, f"{verdict}-message", {"a": 1})


def _summary(
    entries: list[dict[str, object]], *, judged: bool | None, file: str | None = "/g.md", reused: bool | None = None
) -> dict[str, object]:
    return {"guidance": entries, "guidance_judged": judged, "guidance_reused": reused, "guidance_file": file}


LEDGER_ENTRY = {"path": "/l.md", "id": "D-001", "kind": "ledger", "why": "own ledger", "tokens": 3, "score": None}
CLAIM_ENTRY = {"path": "/a.md", "id": "C1", "kind": "claim", "why": "text match", "tokens": 3, "score": None}
ADR_ENTRY = {"path": "/adrs/a.md", "id": "D1", "kind": "decision", "why": "text match", "tokens": 3, "score": None}


@pytest.mark.parametrize(
    ("entries", "judged", "tokens", "line"),
    [
        ([LEDGER_ENTRY, LEDGER_ENTRY], None, 640, "2 ledger decisions, 640 tokens → /g.md"),
        ([LEDGER_ENTRY], None, 5, "1 ledger decision, 5 tokens → /g.md"),
        ([CLAIM_ENTRY, ADR_ENTRY, CLAIM_ENTRY], False, 812, "3 selected (not judged), 812 tokens → /g.md"),
        (
            [LEDGER_ENTRY, LEDGER_ENTRY, CLAIM_ENTRY, ADR_ENTRY, CLAIM_ENTRY],
            False,
            1812,
            "2 ledger decisions, 3 selected (not judged), 1,812 tokens → /g.md",
        ),
        ([LEDGER_ENTRY, CLAIM_ENTRY], True, 9, "1 ledger decision, 1 selected (judged), 9 tokens → /g.md"),
        ([LEDGER_ENTRY, CLAIM_ENTRY], False, None, "1 ledger decision, 1 selected (not judged) → /g.md"),
    ],
)
def test_the_guidance_line_counts_ledger_decisions_and_selected_entries_apart(
    entries: list[dict[str, object]], judged: bool | None, tokens: int | None, line: str
) -> None:
    assert rendering._guidance_summary(_summary(entries, judged=judged), tokens) == line


def test_the_guidance_line_says_a_reused_selection() -> None:
    assert rendering._guidance_summary(
        _summary([LEDGER_ENTRY, LEDGER_ENTRY, CLAIM_ENTRY, ADR_ENTRY, CLAIM_ENTRY], judged=False, reused=True), 812
    ) == ("2 ledger decisions, 3 selected (not judged, reused), 812 tokens → /g.md")


def test_the_guidance_line_names_an_unwritten_packet() -> None:
    assert rendering._guidance_summary(_summary([LEDGER_ENTRY], judged=None, file=None), None) == (
        "1 ledger decision → not written"
    )
