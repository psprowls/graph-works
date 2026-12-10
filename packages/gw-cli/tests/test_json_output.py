from __future__ import annotations

import json
from collections.abc import Callable, Iterator

import pytest
import typer
from gw_cli import errors, json_output, stderr_capture
from gw_cli.json_output import encode
from gw_cli.work_cli import rendering
from typer.testing import CliRunner


@pytest.fixture(autouse=True)
def _restore_json_mode() -> Iterator[None]:
    """Tests here invoke `json_option()`'s callback, which sets the CLI-wide
    vars; restore both afterwards so nothing leaks into another test."""
    mode_token = json_output._JSON_MODE.set(json_output._JSON_MODE.get())
    name_token = json_output._COMMAND_NAME.set(json_output._COMMAND_NAME.get())
    collected_token = json_output._COLLECTED.set(json_output._COLLECTED.get())
    emitted_token = json_output._EMITTED.set(json_output._EMITTED.get())
    yield
    stderr_capture.stop()
    json_output._JSON_MODE.reset(mode_token)
    json_output._COMMAND_NAME.reset(name_token)
    json_output._COLLECTED.reset(collected_token)
    json_output._EMITTED.reset(emitted_token)


def test_encode_preserves_the_cli_json_format() -> None:
    assert encode({"answer": 42, "nested": [True, None]}) == (
        '{\n  "answer": 42,\n  "nested": [\n    true,\n    null\n  ]\n}'
    )


def test_json_option_sets_cli_wide_mode() -> None:
    app = typer.Typer()
    sub = typer.Typer()
    app.add_typer(sub, name="grp")
    seen: dict[str, object] = {}

    @app.callback()
    def root() -> None:
        json_output.reset_json_mode()

    @sub.command("leaf")
    def leaf(as_json: bool = json_output.json_option("x")) -> None:
        seen["mode"] = json_output.json_mode()
        seen["command"] = json_output.command_name()

    result = CliRunner().invoke(app, ["grp", "leaf", "--json"])
    assert result.exit_code == 0, result.output
    assert seen == {"mode": True, "command": "grp leaf"}


def test_json_mode_is_none_until_an_option_runs_and_set_json_mode_records_it() -> None:
    json_output.reset_json_mode()
    assert json_output.json_mode() is None
    assert json_output.command_name() == ""
    json_output.set_json_mode(True, "work next")
    try:
        assert json_output.json_mode() is True
        assert json_output.command_name() == "work next"
    finally:
        json_output.reset_json_mode()


def test_rendering_reexports_are_the_same_objects() -> None:
    assert rendering.json_option is json_output.json_option
    assert rendering.reset_json_mode is json_output.reset_json_mode
    assert rendering.emit is json_output.emit
    assert rendering._set_json_mode is json_output._set_json_mode


def _app(body: Callable[[], None]) -> typer.Typer:
    """A two-level app whose root resets the mode, as `gw`'s own root callback does."""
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


def test_warn_in_json_mode_lands_in_warnings_and_not_stderr() -> None:
    def body() -> None:
        rendering.warn("w")
        json_output.emit({"ok": True})

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["warnings"] == ["w"]
    assert result.stderr == ""


def test_warn_in_human_mode_writes_stderr() -> None:
    def body() -> None:
        rendering.warn("w")

    result = CliRunner().invoke(_app(body), ["grp", "leaf"])
    assert result.exit_code == 0, result.output
    assert result.stderr == "[warn] w\n"


def test_emit_extends_existing_warnings_list() -> None:
    def body() -> None:
        json_output.diagnostic("b")
        json_output.emit({"warnings": ["a"], "after": 1})

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["warnings"] == ["a", "b"]
    assert list(doc) == ["warnings", "after"]


def test_emit_appends_a_new_warnings_key_last() -> None:
    def body() -> None:
        json_output.diagnostic("b")
        json_output.emit({"first": 1, "second": 2})

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert list(json.loads(result.stdout)) == ["first", "second", "warnings"]


def test_a_warning_the_payload_already_carries_is_not_repeated() -> None:
    """Renderers warn a payload's own `warnings` before emitting it."""

    def body() -> None:
        payload = {"warnings": ["a"]}
        for warning in payload["warnings"]:
            rendering.warn(warning)
        rendering.warn("c")
        json_output.emit(payload)

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert json.loads(result.stdout)["warnings"] == ["a", "c"]


def test_emit_without_collected_lines_is_byte_identical() -> None:
    payload = {"warnings": ["a"], "nested": {"x": [1, None]}}

    def body() -> None:
        json_output.emit(payload)

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.stdout == encode(payload) + "\n"
    assert payload == {"warnings": ["a"], "nested": {"x": [1, None]}}


def test_emit_merges_captured_stderr_too() -> None:
    def body() -> None:
        json_output.diagnostic("first")
        typer.echo("second", err=True)
        json_output.emit({})

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert json.loads(result.stdout) == {"warnings": ["first", "second"]}
    assert result.stderr == ""


def test_emit_leaves_a_list_payload_alone() -> None:
    """Checkpoint 2: an array has nowhere to put warnings, so nothing is drained
    into it; the lines still reach stderr when the command closes."""

    def body() -> None:
        json_output.diagnostic("d")
        json_output.emit([1, 2])

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.stdout == encode([1, 2]) + "\n"
    assert result.stderr == "d\n"


def test_envelope_carries_collected_warnings() -> None:
    def body() -> None:
        rendering.warn("w")
        rendering.fail("m", reason="refused")

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.exit_code == 1
    doc = json.loads(result.stdout)
    assert set(doc) == {"error"}
    assert doc["error"]["warnings"] == ["w"]


def test_errors_fail_envelope_carries_collected_warnings() -> None:
    def body() -> None:
        json_output.diagnostic("w")
        errors.fail("m", reason="refused", json_mode=True, command="grp leaf")

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    doc = json.loads(result.stdout)
    assert set(doc) == {"error"}
    assert doc["error"]["warnings"] == ["w"]


def test_emitted_is_set_by_emit_and_reset_per_invocation() -> None:
    seen: list[bool] = []

    def body() -> None:
        seen.append(json_output.emitted())
        json_output.emit({})
        seen.append(json_output.emitted())

    runner = CliRunner()
    runner.invoke(_app(body), ["grp", "leaf", "--json"])
    runner.invoke(_app(body), ["grp", "leaf", "--json"])
    assert seen == [False, True, False, True]


def test_a_diagnostic_after_emit_reaches_stderr_not_the_document() -> None:
    def body() -> None:
        json_output.emit({})
        rendering.warn("late")

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.stdout == "{}\n"
    assert result.stderr == "[warn] late\n"


def test_an_unemitted_diagnostic_is_flushed_to_stderr_on_close() -> None:
    def body() -> None:
        json_output.diagnostic("never emitted")

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.stdout == ""
    assert result.stderr == "never emitted\n"


def test_the_collector_does_not_leak_between_invocations() -> None:
    seen: list[list[str]] = []

    def collect_only() -> None:
        json_output._COLLECTED.set((*json_output._COLLECTED.get(), "stale"))

    def body() -> None:
        seen.append(json_output.collected())

    runner = CliRunner()
    runner.invoke(_app(collect_only), ["grp", "leaf"])
    runner.invoke(_app(body), ["grp", "leaf", "--json"])
    assert seen == [[]]


def test_diagnostic_outside_json_mode_writes_the_line_verbatim() -> None:
    def body() -> None:
        json_output.diagnostic("Warning: x")

    result = CliRunner().invoke(_app(body), ["grp", "leaf"])
    assert result.stderr == "Warning: x\n"


def test_emit_encoded_without_collected_lines_keeps_the_bytes() -> None:
    document = '{"b": 1, "a": [1, 2.50]}'

    def body() -> None:
        json_output.emit_encoded(document)

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.stdout == document + "\n"
    assert result.stderr == ""


def test_emit_encoded_merges_lines_into_an_object_and_stays_compact() -> None:
    def body() -> None:
        json_output.diagnostic("first")
        typer.echo("second", err=True)
        json_output.emit_encoded('{"kind": "function", "name": "alpha"}')

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.stdout == '{"kind": "function", "name": "alpha", "warnings": ["first", "second"]}\n'
    assert result.stderr == ""


def test_emit_encoded_leaves_an_array_alone() -> None:
    def body() -> None:
        json_output.diagnostic("d")
        json_output.emit_encoded('[{"name": "alpha"}]')

    result = CliRunner().invoke(_app(body), ["grp", "leaf", "--json"])
    assert result.stdout == '[{"name": "alpha"}]\n'
    assert result.stderr == "d\n"
