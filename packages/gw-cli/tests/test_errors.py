"""The shared error helper, promoted to the package root by C6 (§4.6)."""

from __future__ import annotations

import json

import pytest
import typer
from gw_cli import errors, exit_codes, json_output
from gw_cli.errors import fail, fail_on
from gw_cli.wiki_cli import errors as wiki_errors
from gw_wire.outcome import Outcome, Verdict


def test_wiki_errors_reexports_the_promoted_helper() -> None:
    """A second copy under wiki_cli would let the two drift apart silently."""
    assert wiki_errors.exit_error is errors.exit_error


def test_exit_error_writes_one_prefixed_line_and_exits_generic(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(typer.Exit) as caught:
        errors.exit_error("boom")

    assert caught.value.exit_code == exit_codes.GENERIC
    captured = capsys.readouterr()
    assert captured.err == "Error: boom\n"
    assert captured.out == ""


def test_exit_error_honours_a_code_and_chains_a_cause() -> None:
    cause = ValueError("underlying")

    with pytest.raises(typer.Exit) as caught:
        errors.exit_error("boom", code=exit_codes.NOT_INITIALIZED, cause=cause)

    assert caught.value.exit_code == exit_codes.NOT_INITIALIZED
    assert caught.value.__cause__ is cause


def test_fail_in_json_mode_emits_one_envelope_and_no_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    json_output.set_json_mode(True, "wiki archive")
    with pytest.raises(typer.Exit) as raised:
        fail("nope", reason="refused", json_mode=True, command="ignored", payload={"ok": False})
    out, err = capsys.readouterr()
    assert raised.value.exit_code == exit_codes.GENERIC
    assert json.loads(out) == {
        "error": {
            "command": "wiki archive",
            "reason": "refused",
            "message": "nope",
            "exit_code": exit_codes.GENERIC,
            "payload": {"ok": False},
        }
    }
    assert err == ""


def test_fail_ignores_its_deprecated_json_mode_argument(capsys: pytest.CaptureFixture[str]) -> None:
    """The CLI-wide mode decides: a stale `json_mode=True` in human mode prints no envelope."""
    with pytest.raises(typer.Exit):
        fail("nope", reason="refused", json_mode=True, command="wiki archive")
    out, err = capsys.readouterr()
    assert (out, err) == ("", "Error: nope\n")


def test_fail_in_human_mode_writes_only_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    cause = ValueError("x")
    with pytest.raises(typer.Exit) as raised:
        fail("nope", reason="io", json_mode=False, command="archive", code=exit_codes.AMBIGUOUS, cause=cause)
    out, err = capsys.readouterr()
    assert out == "" and err == "Error: nope\n"
    assert raised.value.exit_code == exit_codes.AMBIGUOUS and raised.value.__cause__ is cause


def test_fail_rejects_a_reason_outside_the_vocabulary() -> None:
    with pytest.raises(ValueError):
        fail("nope", reason="made-up", json_mode=True, command="archive")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("error: no graph", "Error: no graph\n"),
        ("no graph", "Error: no graph\n"),
        ("error: parse error: line 3", "Error: parse error: line 3\n"),
    ],
)
def test_echo_error_normalizes_only_the_leading_core_prefix(message, expected, capsys) -> None:
    errors.echo_error(message)
    captured = capsys.readouterr()
    assert captured.err == expected
    assert captured.out == ""


def test_exit_error_restyles_a_core_prefixed_message(capsys) -> None:
    with pytest.raises(typer.Exit) as caught:
        errors.exit_error("error: no graph")
    assert caught.value.exit_code == exit_codes.GENERIC
    captured = capsys.readouterr()
    assert captured.err == "Error: no graph\n"
    assert captured.out == ""


@pytest.mark.parametrize("json_mode", [False, True])
def test_work_fail_restyles_the_message_preserving_envelope_code_and_cause(json_mode, capsys) -> None:
    from gw_cli.work_cli import rendering

    json_output.set_json_mode(json_mode, "work archive")
    cause = ValueError("underlying")
    with pytest.raises(typer.Exit) as caught:
        rendering.fail(
            "error: no graph",
            reason="refused",
            code=exit_codes.NOT_INITIALIZED,
            cause=cause,
            payload={"ok": False},
        )
    assert caught.value.exit_code == exit_codes.NOT_INITIALIZED
    assert caught.value.__cause__ is cause
    captured = capsys.readouterr()
    assert captured.err == ("" if json_mode else "Error: no graph\n")
    if json_mode:
        assert json.loads(captured.out) == {
            "error": {
                "command": "work archive",
                "reason": "refused",
                "message": "no graph",
                "exit_code": exit_codes.NOT_INITIALIZED,
                "payload": {"ok": False},
            }
        }
    else:
        assert captured.out == ""


def _fail_on(verdict: Verdict | None, *, refused_reason: str = "refused") -> None:
    json_output.set_json_mode(True, "wiki x")
    fail_on(
        Outcome(verdict, ()),
        {"k": 1},
        json_mode=True,
        command="wiki x",
        refused="was refused",
        incomplete_apply="was incomplete",
        refused_reason=refused_reason,
    )


def test_fail_on_returns_when_the_outcome_is_ok(capsys: pytest.CaptureFixture[str]) -> None:
    _fail_on(None)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize(
    ("verdict", "refused_reason", "reason", "message"),
    (
        ("refused", "refused", "refused", "was refused"),
        ("refused", "unresolved", "unresolved", "was refused"),
        ("incomplete-apply", "unresolved", "incomplete-apply", "was incomplete"),
    ),
)
def test_fail_on_maps_a_verdict_to_its_reason_and_message(
    capsys: pytest.CaptureFixture[str], verdict: Verdict, refused_reason: str, reason: str, message: str
) -> None:
    with pytest.raises(typer.Exit):
        _fail_on(verdict, refused_reason=refused_reason)
    error = json.loads(capsys.readouterr().out)["error"]
    assert (error["reason"], error["message"], error["payload"]) == (reason, message, {"k": 1})


@pytest.mark.parametrize("verdict", ["conflict", "incomplete"])
def test_fail_on_rejects_a_verdict_it_has_no_message_for(verdict: Verdict) -> None:
    with pytest.raises(AssertionError, match=verdict):
        _fail_on(verdict)


@pytest.mark.parametrize(
    ("code", "reason"),
    (
        (exit_codes.NOT_INITIALIZED, "workspace"),
        (exit_codes.SCHEMA_MISMATCH, "workspace"),
        (exit_codes.NOT_IN_GIT_REPO, "not-a-repo"),
        (exit_codes.AMBIGUOUS, "unresolved"),
        (2, "usage"),
        (exit_codes.GENERIC, "refused"),
    ),
)
def test_exit_error_in_json_mode_emits_envelope_and_no_stderr(
    capsys: pytest.CaptureFixture[str], code: int, reason: str
) -> None:
    json_output.set_json_mode(True, "work next")
    with pytest.raises(typer.Exit) as caught:
        errors.exit_error("error: no graph", code=code)
    assert caught.value.exit_code == code
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "error": {
            "command": "work next",
            "reason": reason,
            "message": "no graph",
            "exit_code": code,
            "payload": None,
        }
    }


def test_exit_error_in_json_mode_honours_an_explicit_reason_and_payload(capsys: pytest.CaptureFixture[str]) -> None:
    json_output.set_json_mode(True, "work next")
    with pytest.raises(typer.Exit):
        errors.exit_error("boom", reason="io", payload={"k": 1})
    error = json.loads(capsys.readouterr().out)["error"]
    assert (error["reason"], error["payload"]) == ("io", {"k": 1})


def test_exit_error_in_json_mode_carries_collected_warnings(capsys: pytest.CaptureFixture[str]) -> None:
    json_output.set_json_mode(True, "work next")
    json_output.diagnostic("careful")
    with pytest.raises(typer.Exit):
        errors.exit_error("boom")
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out)["error"]["warnings"] == ["careful"]


def test_exit_error_after_emit_writes_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    json_output.set_json_mode(True, "work next")
    json_output.emit({"ok": True})
    with pytest.raises(typer.Exit) as caught:
        errors.exit_error("boom", code=exit_codes.NOT_INITIALIZED)
    assert caught.value.exit_code == exit_codes.NOT_INITIALIZED
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"ok": True}
    assert captured.err == ""


def test_exit_error_human_mode_unchanged(capsys: pytest.CaptureFixture[str]) -> None:
    json_output.set_json_mode(False, "work next")
    with pytest.raises(typer.Exit):
        errors.exit_error("x")
    captured = capsys.readouterr()
    assert captured.err == "Error: x\n"
    assert captured.out == ""


@pytest.mark.parametrize(
    ("code", "reason"),
    (
        (3, "workspace"),
        (4, "workspace"),
        (5, "not-a-repo"),
        (7, "unresolved"),
        (2, "usage"),
        (1, "refused"),
        (6, "refused"),
    ),
)
def test_default_reason_maps_exit_codes(code: int, reason: str) -> None:
    assert errors.default_reason(code) == reason
