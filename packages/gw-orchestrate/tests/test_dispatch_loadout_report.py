"""Dispatch reports `applied` or `unconfirmed` for a loadout, from the receipt the wrapper leaves."""

from __future__ import annotations

import pytest
from gw_kernel.workspace import loadout_notes as notes
from gw_orchestrate import loadout_delivery as ld
from gw_orchestrate import loadout_receipt as lr
from gw_orchestrate.dispatch import DELIVERY_READS
from test_dispatch_loadout_note import CLAUDE, _write, note
from test_orchestrate_dispatch import env as base_env  # noqa: F401 - registered pytest fixture
from test_orchestrate_dispatch import receipt_sleep, record, run

TERMINAL = "term_1"
CODEX_STYLED = "---\nagent: codex\nmodel: gpt\noutput_style: Explanatory\n---\n"


@pytest.fixture(name="env")
def loadout_env(request: pytest.FixtureRequest):
    env = request.getfixturevalue("base_env")
    env[1]["dispatches"][0]["loadout"] = {"name": "x", "content_hash": _write(env[0], "x", CLAUDE)}
    return env


def answer(env, outcome=notes.APPLIED, *, warnings=(), token=None, terminal=TERMINAL):
    """What the wrapper does: answer the note that dispatch left."""
    written = note(env)
    assert written is not None
    receipt = notes.LoadoutReceipt(token or written.token, written.snapshot_hash, terminal, outcome, tuple(warnings))
    notes.write_loadout_receipt(env[0], env[4], receipt)


def run_with_receipt(env, **receipt):
    return run(env, sleep=lambda _: answer(env, **receipt))


def test_a_matching_receipt_that_records_success_is_applied_with_its_warnings(env) -> None:
    result = run_with_receipt(env, warnings=("plugin p is skipped",))

    assert result.ok, result.failure
    assert result.loadout == lr.LoadoutOutcome("applied", None, ("plugin p is skipped",))
    stored = record(env).attempts[-1].steps["probe"].result["loadout"]
    assert stored == {"outcome": "applied", "detail": None, "warnings": ["plugin p is skipped"]}


def test_no_receipt_at_all_says_gw_claude_is_probably_not_orcas_command(env) -> None:
    sleeps: list[float] = []

    result = run(env, sleep=sleeps.append, settle_seconds=4)

    assert result.ok, result.failure
    assert result.status == "dispatched" and result.loadout is not None
    assert result.loadout.outcome == "unconfirmed"
    assert "gw-claude is probably not set as Orca's Claude command" in result.loadout.detail
    # The delivery check and the receipt check share one wait, so the probe step sleeps no longer than it
    # does without a loadout: the same total as test_worker_asking_for_its_brief_is_submitted_but_unverified.
    assert sleeps == [4, 4, 4]
    assert sum(sleeps) == (1 + DELIVERY_READS - 1) * 4


def test_a_receipt_uses_the_wait_a_prompt_delivery_left_unused(env) -> None:
    sleeps: list[float] = []
    verify = receipt_sleep(env)

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        verify(seconds)

    result = run(env, sleep=sleep, settle_seconds=4)

    assert result.ok and result.delivery == "verified" and result.loadout.outcome == "unconfirmed"
    # One sleep before the probe's first read; delivery verified at once, so the receipt waits twice, no more.
    assert sleeps == [4, 4, 4]


def test_a_recorded_failure_gives_its_reason(env) -> None:
    result = run_with_receipt(env, outcome=notes.FAILED, warnings=("the loadout file is not readable",))

    assert result.ok
    assert result.loadout.outcome == "unconfirmed"
    assert "the loadout file is not readable" in result.loadout.detail


@pytest.mark.parametrize("which", ["token", "terminal"])
def test_a_receipt_with_another_token_or_terminal_does_not_match(env, which) -> None:
    receipt = {"token": "f" * 32} if which == "token" else {"terminal": "term_other"}

    result = run_with_receipt(env, **receipt)

    assert result.ok and result.loadout.outcome == "unconfirmed"
    assert (lr.NO_RECEIPT if which == "token" else lr.OTHER_TERMINAL) == result.loadout.detail


def test_a_chat_workers_structworker_handle_matches_when_dispatch_knows_the_same_handle(env) -> None:
    env[2].start["terminal"] = "structworker_9"

    result = run_with_receipt(env, terminal="structworker_9")

    assert result.loadout.outcome == "applied"


def test_a_skipped_probe_says_it_was_not_checked(env) -> None:
    result = run(env, probe=False)

    assert result.ok and result.probe == "skipped"
    assert result.loadout == lr.LoadoutOutcome("unconfirmed", lr.NOT_CHECKED)
    assert record(env).attempts[-1].steps["probe"].result["loadout"]["detail"] == lr.NOT_CHECKED


def test_a_worker_with_no_note_is_applied_with_a_warning_for_each_dropped_part(env) -> None:
    layout = env[0]
    env[1]["dispatches"][0]["agent"] = "codex"
    env[1]["dispatches"][0]["loadout"] = {"name": "c", "content_hash": _write(layout, "c", CODEX_STYLED)}

    result = run(env)

    assert result.ok, result.failure
    assert result.loadout is not None and result.loadout.outcome == "applied"
    assert result.loadout.detail is None
    assert ld.journaled_loadout(record(env).attempts[-1])["warnings"] == list(result.loadout.warnings)
    assert result.loadout.warnings


def test_a_workspace_root_worker_reports_the_dropped_parts_even_with_the_probe_off(env) -> None:
    layout = env[0]
    env[1]["dispatches"][0]["placement"] = None
    env[2].worktrees["id:wt1"] = {**env[2].worktrees["id:wt1"], "path": str(layout.root), "branch": None}

    result = run(env, probe=False)

    assert result.ok, result.failure
    assert result.loadout is not None and result.loadout.outcome == "applied"
    assert any("workspace root" in w for w in result.loadout.warnings)


def test_a_dispatch_with_no_loadout_reports_no_outcome_and_journals_none(env) -> None:
    env[1]["dispatches"][0]["loadout"] = None

    result = run(env)

    assert result.ok and result.loadout is None
    assert "loadout" not in record(env).attempts[-1].steps["probe"].result


def test_neither_outcome_changes_the_dispatch_status(env) -> None:
    first = run(env)
    assert first.ok and first.status == "dispatched" and first.loadout.outcome == "unconfirmed"
    assert record(env).attempts[-1].complete


def test_a_rerun_raises_unconfirmed_to_applied_even_when_delivery_is_verified(env) -> None:
    first = run(env, sleep=receipt_sleep(env))
    assert first.delivery == "verified" and first.loadout.outcome == "unconfirmed"
    answer(env, warnings=("late",))
    calls = len(env[2].calls)

    again = run(env)

    assert again.status == "existing"
    assert again.loadout == lr.LoadoutOutcome("applied", None, ("late",))
    assert env[2].names()[calls:] == ["task_list"]
    assert record(env).attempts[-1].steps["probe"].result["loadout"]["outcome"] == "applied"


def test_a_rerun_never_lowers_applied(env) -> None:
    assert run_with_receipt(env).loadout.outcome == "applied"
    notes.remove_loadout_note(env[0], env[4])
    before = record(env)

    again = run(env)

    assert again.status == "existing" and again.loadout.outcome == "applied"
    assert record(env) == before


def test_a_rerun_with_the_probe_off_does_not_read_the_receipt(env) -> None:
    assert run(env).loadout.outcome == "unconfirmed"
    answer(env)
    before = record(env)

    again = run(env, probe=False)

    assert again.loadout.outcome == "unconfirmed"
    assert record(env) == before
