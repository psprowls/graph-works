"""Stderr capture for the length of a `--json` command (`gw_cli.stderr_capture`)."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from collections.abc import Callable, Iterator

import pytest
import typer
from gw_cli import json_output, stderr_capture
from gw_cli.logging_config import configure_verbose_logging
from typer.testing import CliRunner


@pytest.fixture(autouse=True)
def _isolate() -> Iterator[None]:
    """Restore the JSON-mode vars and the verbose-logging handlers, and never
    let a capture outlive a test."""
    mode_token = json_output._JSON_MODE.set(json_output._JSON_MODE.get())
    name_token = json_output._COMMAND_NAME.set(json_output._COMMAND_NAME.get())
    collected_token = json_output._COLLECTED.set(json_output._COLLECTED.get())
    emitted_token = json_output._EMITTED.set(json_output._EMITTED.get())
    root = logging.getLogger()
    trace = logging.getLogger("subagents_io.pool.trace")
    saved = (root.handlers[:], root.level, trace.handlers[:], trace.level, trace.propagate)
    yield
    stderr_capture.stop()
    root.handlers[:], root.level, trace.handlers[:] = saved[0], saved[1], saved[2]
    trace.setLevel(saved[3])
    trace.propagate = saved[4]
    json_output._JSON_MODE.reset(mode_token)
    json_output._COMMAND_NAME.reset(name_token)
    json_output._COLLECTED.reset(collected_token)
    json_output._EMITTED.reset(emitted_token)


def _app(body: Callable[[], None]) -> typer.Typer:
    app = typer.Typer()
    sub = typer.Typer()
    app.add_typer(sub, name="grp")

    @app.callback()
    def root() -> None:
        json_output.reset_json_mode()

    @sub.command("leaf")
    def leaf(as_json: bool = json_output.json_option("x")) -> None:
        body()

    return app


def test_python_stderr_write_is_captured() -> None:
    seen: dict[str, object] = {}

    def body() -> None:
        print("boom", file=sys.stderr)
        seen["drained"] = stderr_capture.drain()
        json_output.emit({})

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert result.stdout == "{}\n"
    assert seen["drained"] == ["boom"]


def test_subprocess_stderr_lands_in_warnings() -> None:
    def body() -> None:
        subprocess.run([sys.executable, "-c", "import sys; sys.stderr.write('child\\n')"], check=True)
        json_output.emit({})

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"warnings": ["child"]}
    assert result.stderr == ""


def test_drain_returns_only_new_non_blank_lines() -> None:
    seen: list[list[str]] = []

    def body() -> None:
        sys.stderr.write("one  \n\n   \n")
        seen.append(stderr_capture.drain())
        sys.stderr.write("two\n")
        seen.append(stderr_capture.drain())
        seen.append(stderr_capture.drain())

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.exit_code == 0, result.output
    assert seen == [["one"], ["two"], []]


def test_verbose_logging_bypasses_capture(capfd: pytest.CaptureFixture[str]) -> None:
    configure_verbose_logging(1)
    seen: dict[str, object] = {}

    def body() -> None:
        logging.getLogger("t").info("visible")
        seen["drained"] = stderr_capture.drain()

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.exit_code == 0, result.output
    assert "visible" in capfd.readouterr().err
    assert not any("visible" in line for line in seen["drained"])  # type: ignore[attr-defined]


def test_capture_is_reset_between_invocations() -> None:
    def body() -> None:
        typer.echo("e", err=True)

    runner = CliRunner()
    first = runner.invoke(_app(body), ["grp", "leaf", "--json"])
    assert first.exit_code == 0, first.output
    # Never drained, so stop() replays it to the restored (CliRunner's) stderr.
    assert first.stderr == "e\n"
    assert stderr_capture.active() is False

    second = runner.invoke(_app(body), ["grp", "leaf"])
    assert second.exit_code == 0, second.output
    assert second.stderr == "e\n"
    assert stderr_capture.active() is False


def test_capture_stops_when_the_command_raises() -> None:
    def body() -> None:
        raise RuntimeError("kaput")

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert isinstance(result.exception, RuntimeError)
    assert stderr_capture.active() is False


def test_human_mode_never_starts_capture() -> None:
    seen: dict[str, object] = {}

    def body() -> None:
        seen["active"] = stderr_capture.active()

    result = CliRunner().invoke(_app(body), ["grp", "leaf"])
    assert result.exit_code == 0, result.output
    assert seen["active"] is False


def test_start_is_idempotent_and_stop_restores_everything(capfd: pytest.CaptureFixture[str]) -> None:
    before = sys.stderr
    stderr_capture.start()
    try:
        inner = sys.stderr
        stderr_capture.start()
        assert sys.stderr is inner
        assert stderr_capture.active() is True
        print("drained", file=sys.stderr)
        assert stderr_capture.drain() == ["drained"]
        print("leftover", file=sys.stderr)
        assert "leftover" not in capfd.readouterr().err
    finally:
        stderr_capture.stop()
    stderr_capture.stop()
    assert sys.stderr is before
    assert stderr_capture.active() is False
    print("shown", file=sys.stderr)
    err = capfd.readouterr().err
    assert err.splitlines() == ["leftover", "shown"]


def test_stop_and_drain_without_start_are_harmless() -> None:
    stderr_capture.stop()
    assert stderr_capture.drain() == []
    assert stderr_capture.active() is False
