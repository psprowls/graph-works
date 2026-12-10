"""`gw_cli.cli.run`: usage errors and uncaught exceptions under `--json` are envelopes.

The subprocess tests go through the installed console script, so they cover
`main()` itself; the in-process tests drive `run()` directly.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from typing import Never

import click
import helpers
import pytest
import typer
from gw_cli import cli, json_output, stderr_capture
from gw_cli.cli import app, run
from gw_cli.util_cli import describe


def _gw(*argv: str, merge_stderr: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(helpers.console_script("gw")), *argv],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env={**os.environ, "COLUMNS": "80", "NO_COLOR": "1", "TERM": "dumb"},
        check=False,
    )


def _crash(*_args: object, **_kwargs: object) -> Never:
    raise RuntimeError("x")


def test_usage_error_before_json_callback_is_usage_envelope() -> None:
    """A missing argument after `--json` is one envelope on the merged streams, exit 2."""
    completed = _gw("work", "advance", "--json", merge_stderr=True)

    assert completed.returncode == 2
    doc = json.loads(completed.stdout)
    assert doc["error"]["reason"] == "usage"
    assert doc["error"]["exit_code"] == 2
    assert doc["error"]["command"] == "work advance"
    assert "Missing argument" in doc["error"]["message"]


def test_unknown_option_json_is_usage_envelope() -> None:
    """`--json` on a verb that has none still asks for JSON: the usage error is an envelope."""
    completed = _gw("graph", "export", "--json", merge_stderr=True)

    assert completed.returncode == 2
    doc = json.loads(completed.stdout)
    assert doc["error"]["reason"] == "usage"
    assert doc["error"]["command"] == "graph export"


def test_json_after_double_dash_does_not_trigger_envelope() -> None:
    completed = _gw("version", "--", "--json")

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert "Got unexpected extra argument" in completed.stderr


def test_uncaught_exception_is_internal_envelope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_json_help_payload", _crash)

    code = run(["help", "--json"])

    assert code == 1
    out, err = capsys.readouterr()
    doc = json.loads(out)
    assert doc["error"]["reason"] == "internal"
    assert doc["error"]["message"] == "RuntimeError: x"
    assert doc["error"]["exit_code"] == 1
    assert doc["error"]["command"] == "help"
    assert "RuntimeError: x" in doc["error"]["payload"]["traceback"]
    assert err == ""
    assert not stderr_capture.active()


def test_uncaught_exception_human_mode_reraises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_json_help_payload", _crash)

    with pytest.raises(RuntimeError, match="x"):
        run(["help", "graph"])


def test_success_returns_zero_and_leaves_output_alone(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["help", "--json"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["path"] == []
    assert err == ""


def test_help_with_json_prints_human_help() -> None:
    completed = _gw("work", "next", "--json", "--help")

    assert completed.returncode == 0
    assert "Usage:" in completed.stdout
    with pytest.raises(json.JSONDecodeError):
        json.loads(completed.stdout)


def test_help_json_unknown_path_is_usage_envelope() -> None:
    completed = _gw("help", "nope", "--json")

    assert completed.returncode == 2
    doc = json.loads(completed.stdout)
    assert doc["error"]["reason"] == "usage"
    assert doc["error"]["command"] == "help"
    assert doc["error"]["message"].startswith("unknown command path: nope")
    assert completed.stderr == ""


def test_human_usage_error_output_unchanged() -> None:
    """The human usage error is click's standalone text, pinned."""
    completed = _gw("work", "advance")

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr == (
        "Usage: gw work advance [OPTIONS] {path}\n"
        "Try 'gw work advance --help' for help.\n"
        "╭─ Error ──────────────────────────────────────────────────────────────────────╮\n"
        "│ Missing argument 'path'.                                                     │\n"
        "╰──────────────────────────────────────────────────────────────────────────────╯\n"
    )


@pytest.mark.parametrize("argv", [["work", "advance"], ["version", "extra"], ["nope"], ["--bogus"]])
def test_human_usage_error_matches_the_standalone_path(argv: list[str], capfd: pytest.CaptureFixture[str]) -> None:
    """`run` reports a human usage error byte-for-byte as typer's standalone mode did."""
    with pytest.raises(SystemExit) as standalone:
        app(args=argv, prog_name="gw")
    expected = capfd.readouterr()

    code = run(argv)
    actual = capfd.readouterr()

    assert code == standalone.value.code
    assert actual == expected


def _eof(*_args: object, **_kwargs: object) -> Never:
    raise EOFError  # typer turns this into Abort


def test_keyboard_interrupt_returns_130(monkeypatch: pytest.MonkeyPatch) -> None:
    def _interrupt(*_args: object, **_kwargs: object) -> Never:
        raise KeyboardInterrupt  # typer turns this into Exit(130), not Abort

    monkeypatch.setattr(cli, "_json_help_payload", _interrupt)
    assert run(["help", "graph"]) == 130


def test_human_abort_matches_the_standalone_path(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_json_help_payload", _eof)
    with pytest.raises(SystemExit) as standalone:
        app(args=["help", "graph"], prog_name="gw")
    expected = capfd.readouterr()
    assert run(["help", "graph"]) == standalone.value.code == 1
    assert capfd.readouterr() == expected


def test_abort_under_json_is_refused_envelope(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def _abort(*_args: object, **_kwargs: object) -> Never:
        raise typer.Abort

    monkeypatch.setattr(cli, "_json_help_payload", _abort)

    assert run(["help", "--json"]) == 1
    out, err = capfd.readouterr()
    error = json.loads(out)["error"]
    assert (error["reason"], error["message"], error["exit_code"]) == ("refused", "Aborted!", 1)
    assert err == ""


def test_crash_after_the_document_puts_the_traceback_on_stderr(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """No second document can follow the first, so the crash is reported on the real stderr."""
    original = json_output.emit
    # Import every lazily-loaded sub-app first: one imported while `emit` is patched binds
    # the crashing function by name and keeps it for the rest of this worker's tests.
    typer.main.get_command(app).commands  # noqa: B018

    def _emit_then_crash(payload: object) -> Never:
        original(payload)
        raise RuntimeError("boom")

    monkeypatch.setattr(cli.json_cli, "emit", _emit_then_crash)

    assert run(["help", "--json"]) == 1
    out, err = capfd.readouterr()
    assert json.loads(out)["path"] == []
    assert "Traceback" in err
    assert "RuntimeError: boom" in err
    assert not stderr_capture.active()


def test_real_click_exception_under_json_is_usage_envelope(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def _click_failure() -> Never:
        raise click.ClickException("bad")

    monkeypatch.setattr(describe, "surface_payload", _click_failure)

    assert run(["util", "describe-surface", "--json"]) == 1
    out, err = capfd.readouterr()
    error = json.loads(out)["error"]
    assert (error["reason"], error["message"], error["exit_code"]) == ("usage", "bad", 1)
    assert err == ""

    json_output.reset_json_mode()
    with pytest.raises(click.ClickException):
        run(["util", "describe-surface"])


def test_usage_error_after_json_callback_stops_the_capture(capfd: pytest.CaptureFixture[str]) -> None:
    """The json callback starts the capture and the click context never closes; `run` still stops it."""
    code = run(["work", "advance", "--json"])

    assert code == 2
    out, err = capfd.readouterr()
    assert json.loads(out)["error"]["reason"] == "usage"
    assert err == ""
    assert not stderr_capture.active()

    json_output.reset_json_mode()
    assert run(["work", "advance"]) == 2
    out, err = capfd.readouterr()
    assert out == ""
    assert "Missing argument" in err


def test_wants_json_prefers_the_recorded_mode() -> None:
    json_output.set_json_mode(False, "work next")
    assert cli._wants_json(["work", "next", "--json"]) is False
    json_output.reset_json_mode()
    assert cli._wants_json(["work", "next", "--json"]) is True
    assert cli._wants_json(["work", "next", "--", "--json"]) is False
    assert cli._wants_json(["work", "next", "--json=1"]) is False


def _noisy(then: BaseException) -> Callable[..., Never]:
    """A stand-in command body: one collected diagnostic, one `sys.stderr` write and one
    child-process stderr write, then *then* is raised."""

    def _body(*_args: object, **_kwargs: object) -> Never:
        json_output.diagnostic("collected line")
        print("python stderr line", file=sys.stderr)
        subprocess.run(
            [sys.executable, "-c", "import sys; sys.stderr.write('child stderr line\\n')"],
            check=True,
        )
        raise then

    return _body


def test_crash_under_json_puts_every_collected_line_in_the_envelope(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """The command context closes while the exception propagates; nothing spills ahead of the envelope."""
    monkeypatch.setattr(cli, "_json_help_payload", _noisy(RuntimeError("x")))

    assert run(["help", "--json"]) == 1
    out, err = capfd.readouterr()
    error = json.loads(out)["error"]
    assert error["reason"] == "internal"
    assert error["warnings"] == ["collected line", "python stderr line", "child stderr line"]
    assert err == ""
    assert not stderr_capture.active()


def test_keyboard_interrupt_under_json_is_refused_envelope(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_json_help_payload", _noisy(KeyboardInterrupt()))

    assert run(["help", "--json"]) == 130
    out, err = capfd.readouterr()
    error = json.loads(out)["error"]
    assert (error["reason"], error["message"], error["exit_code"]) == ("refused", "Interrupted", 130)
    assert error["warnings"] == ["collected line", "python stderr line", "child stderr line"]
    assert err == ""
    assert not stderr_capture.active()


def test_without_run_the_close_callback_still_stops_the_capture_and_drops_nothing(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """In-process, with no `run()` wrapping the call, the context's close is the safety net."""
    monkeypatch.setattr(cli, "_json_help_payload", _noisy(RuntimeError("x")))

    with pytest.raises(RuntimeError, match="x"):
        app(args=["help", "--json"], prog_name="gw", standalone_mode=False)

    out, err = capfd.readouterr()
    assert out == ""
    assert sorted(err.splitlines()) == ["child stderr line", "collected line", "python stderr line"]
    assert not stderr_capture.active()


def test_json_mode_does_not_leak_between_run_calls(capfd: pytest.CaptureFixture[str]) -> None:
    """A root-level usage error fires before the root callback resets the mode; `run()` resets it first."""
    assert run(["version", "--json"]) == 0
    capfd.readouterr()
    assert run(["--bogus"]) == 2
    out, err = capfd.readouterr()
    assert out == ""
    assert "No such option: --bogus" in err

    assert run(["version"]) == 0
    capfd.readouterr()
    assert run(["--bogus", "--json"]) == 2
    out, err = capfd.readouterr()
    assert json.loads(out)["error"]["reason"] == "usage"
    assert err == ""


def test_typer_usage_errors_and_aborts_are_the_classes_run_catches() -> None:
    """`cli` imports these from typer's private click fork; an upgrade that moves them fails here."""
    assert issubclass(typer.BadParameter, cli.ClickException)
    assert issubclass(typer.Abort, cli.Abort)
    assert not issubclass(cli.ClickException, click.ClickException)
