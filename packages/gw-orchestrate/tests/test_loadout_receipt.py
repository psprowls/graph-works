"""The receipt judgement and the journaled shapes, without a dispatch."""

from __future__ import annotations

import pytest
from gw_kernel.workspace import loadout_notes as notes
from gw_orchestrate import loadout_delivery as ld
from gw_orchestrate import loadout_receipt as lr

HASH = "a" * 64


def test_an_outcome_round_trips_through_the_journal() -> None:
    outcome = lr.LoadoutOutcome("unconfirmed", "why", ("w",))
    assert lr.outcome_from_journal(outcome.journal()) == outcome


@pytest.mark.parametrize(
    "value",
    [
        None,
        {"outcome": "applied"},
        {"outcome": "maybe", "detail": None, "warnings": []},
        {"outcome": "applied", "detail": 3, "warnings": []},
        {"outcome": "applied", "detail": None, "warnings": [1]},
        {"outcome": "applied", "detail": None, "warnings": "w"},
    ],
)
def test_a_malformed_journaled_outcome_is_not_one(value) -> None:
    assert not lr.valid_journal_outcome(value)
    assert lr.outcome_from_journal(value) is None


def test_an_attempt_with_no_loadout_has_no_outcome(tmp_path) -> None:
    assert lr.report(None, None, tmp_path, "term_1", probed=True, seconds=0, sleep=lambda _: None) is None  # type: ignore[arg-type]


def test_a_journaled_note_with_no_token_is_unconfirmed(tmp_path) -> None:
    journal = {"name": "x", "content_hash": HASH, "token": None, "note": True}
    got = lr.report(None, journal, tmp_path, "term_1", probed=True, seconds=0, sleep=lambda _: None)  # type: ignore[arg-type]
    assert got == lr.LoadoutOutcome("unconfirmed", lr.NO_TOKEN)


def test_a_receipt_with_an_outcome_dispatch_does_not_know_is_unconfirmed() -> None:
    got = lr._judge(notes.LoadoutReceipt("t", None, "term_1", "weird"), "term_1")
    assert got.outcome == "unconfirmed"


def test_a_failure_with_no_reason_still_says_so() -> None:
    got = lr._judge(notes.LoadoutReceipt("t", None, "term_1", notes.FAILED), "term_1")
    assert got.outcome == "unconfirmed" and "no reason recorded" in (got.detail or "")


def test_with_no_terminal_handle_to_compare_the_token_alone_matches() -> None:
    got = lr._judge(notes.LoadoutReceipt("t", None, "structworker_1", notes.APPLIED, ("w",)), None)
    assert got == lr.LoadoutOutcome("applied", None, ("w",))


def test_a_journaled_loadout_may_carry_warnings_and_only_strings() -> None:
    base = {"name": "x", "content_hash": HASH, "token": None, "note": False}
    assert ld.valid_journal_loadout({**base, "warnings": ["w"]})
    assert ld.valid_journal_loadout(base)
    assert not ld.valid_journal_loadout({**base, "warnings": [1]})
    assert not ld.valid_journal_loadout({**base, "warnings": "w"})
    assert not ld.valid_journal_loadout({**base, "extra": 1})
