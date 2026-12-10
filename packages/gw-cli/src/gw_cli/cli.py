"""`gw` — the graph-works CLI root and its machine-readable help surface."""

from __future__ import annotations

import importlib.metadata
import io
import sys
import traceback
from typing import Any, cast

import click
import typer
import typer.core
from gw_wire.errors import error_envelope
from gw_wire.identity import version_payload

# Private on purpose: Typer vendors its own click fork (`typer._click`), and every
# usage error and abort it raises is an instance of *these* classes, not of the real
# `click` package's -- `except click.ClickException` would miss them. typer exposes
# no public alias for the base classes; `test_main_envelopes.py` pins that
# `typer.BadParameter`/`typer.Abort` still resolve here, so an upgrade that moves
# them fails a test instead of `gw` failing at import time.
from typer._click.exceptions import Abort, ClickException

# Aliased: `help_command`'s `json_output` parameter is frozen in the surface
# golden by that name, and would otherwise shadow the module in its body.
from gw_cli import json_output as json_cli
from gw_cli import stderr_capture
from gw_cli.errors import exit_error
from gw_cli.introspection import TyperCommand, command_to_help_entry, json_safe_default
from gw_cli.lazy_group import LazyRootGroup
from gw_cli.logging_config import configure_verbose_logging

# test_cli.py imports these by their old private names and must not be edited; keep as aliases.
_command_to_help_entry = command_to_help_entry
_json_safe_default = json_safe_default

#: The exit code Typer substitutes for a KeyboardInterrupt.
_INTERRUPTED = 130

app = typer.Typer(name="gw", cls=LazyRootGroup, help="gw: graph-works CLI.", no_args_is_help=True)


@app.callback()
def _root(
    verbose: int = typer.Option(
        0,
        "--verbose",
        "-v",
        count=True,
        help=(
            "Stream a live execution log to stderr (-v = INFO, -vv = DEBUG). stderr only — stdout "
            "stays clean, so `gw -v scan ... --json | jq` still works. Independent of a command's "
            "own --quiet."
        ),
    ),
) -> None:
    """gw: graph-works CLI."""
    configure_verbose_logging(verbose)
    # Click runs the group callback before `cmd.make_context()` parses the
    # subcommand's own options, so this reset always precedes that command's
    # `json_option()` callback -- including the `gw next` root alias, which
    # reuses `gw work next`'s own callback object and would otherwise be
    # missed by a `work_app`-level callback.
    json_cli.reset_json_mode()


def _json_help_payload(command_path: tuple[str, ...] = ()) -> dict[str, Any]:
    """Build machine-readable CLI help for the root app or a nested command."""
    root_command = cast(TyperCommand, typer.main.get_command(app))
    current = root_command
    resolved_path: list[str] = []

    for part in command_path:
        if not isinstance(current, typer.core.TyperGroup) or part not in current.commands:
            available = sorted(current.commands) if isinstance(current, typer.core.TyperGroup) else []
            raise click.ClickException(
                f"unknown command path: {' '.join(command_path)}"
                + (f" (available: {', '.join(available)})" if available else "")
            )
        current = cast(TyperCommand, current.commands[part])
        resolved_path.append(part)

    command_name = " ".join([root_command.name or "gw", *resolved_path])
    payload = command_to_help_entry(current, name=command_name)
    payload["schema_version"] = 1
    payload["path"] = resolved_path
    return payload


@app.command(name="help")
def help_command(
    command: list[str] = typer.Argument(  # noqa: B008 -- Typer declares CLI arguments in defaults
        None, help="Optional command path, e.g. graph describe."
    ),
    json_output: bool = json_cli.json_option("Emit machine-readable help as JSON."),
) -> None:
    """Show gw help, optionally as machine-readable JSON."""
    command_path = tuple(command or ())
    if json_output:
        try:
            payload = _json_help_payload(command_path)
        except click.ClickException as exc:
            exit_error(exc.message, code=2, cause=exc, reason="usage")
        json_cli.emit(payload)
        return

    ctx = click.Context(cast(click.Command, typer.main.get_command(app)), info_name="gw")
    if not command_path:
        typer.echo(ctx.get_help())
        return

    try:
        payload = _json_help_payload(command_path)
    except click.ClickException as exc:
        # Click's usage code, deliberately not exit_codes.STALE.
        exit_error(exc.message, code=2, cause=exc)

    typer.echo(f"Usage: {payload['name']} {' '.join(payload['usage'])}".rstrip())
    if payload["help"]:
        typer.echo("")
        typer.echo(payload["help"])


@app.command()
def version(
    json_output: bool = json_cli.json_option('Emit {"cli": "gw-cli", "version": …} as JSON.'),
) -> None:
    """Print version and exit."""
    v = importlib.metadata.version("gw-cli")
    if json_output:
        json_cli.emit(version_payload("gw-cli", v))
        return
    typer.echo(f"gw {v}")


def force_lf_newlines(*streams: object) -> None:
    """Pin the process's own text streams to LF.

    `sys.stdout` is built by the interpreter with `newline=None`, which translates every
    `"\n"` written through it to `os.linesep` -- CRLF on Windows. Every `typer.echo` in
    this package therefore emits CRLF there, including the ~20 `--json` payloads, which
    breaks byte comparison against a golden even though the content is identical. No
    `open()` call is involved, so `scripts/check_text_io_explicit.py` cannot see this
    site; it is fixed once here instead of at every echo.

    The `isinstance` narrowing is load-bearing twice over: `TextIO` has no `reconfigure`
    in typeshed (so `sys.stdout.reconfigure(...)` fails `mypy --strict` on both platform
    arms), and a substituted stream -- pytest capture, `CliRunner`, `pythonw`'s `None` --
    is left untouched rather than crashed on.
    """
    for stream in streams:
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(newline="\n")


def _wants_json(argv: list[str]) -> bool:
    """Whether this invocation asked for JSON: the recorded mode when a `json_option()` ran,
    otherwise the exact token `--json` before any `--`. The only place argv is inspected."""
    mode = json_cli.json_mode()
    if mode is not None:
        return mode
    end = argv.index("--") if "--" in argv else len(argv)
    return "--json" in argv[:end]


def _command_path(argv: list[str]) -> str:
    """Best-effort command path for an envelope no `json_option()` named: the leading
    tokens before the first option."""
    words: list[str] = []
    for token in argv:
        if token.startswith("-"):
            break
        words.append(token)
    return " ".join(words)


def _emit_envelope(argv: list[str], *, reason: str, message: str, exit_code: int, payload: object) -> None:
    """One `error_envelope` on stdout, unless the command already emitted its document."""
    if json_cli.json_mode() is None:
        json_cli.set_json_mode(True, _command_path(argv))
        stderr_capture.start()
    if json_cli.emitted():
        return
    json_cli.emit(
        error_envelope(
            command=json_cli.command_name(),
            reason=reason,
            message=message,
            exit_code=exit_code,
            payload=payload,
            warnings=json_cli.collected(),
        )
    )


def _show_human(exc: ClickException) -> None:
    """Report *exc* exactly as Typer's standalone mode does."""
    if typer.core.HAS_RICH and app.rich_markup_mode is not None:
        from typer import rich_utils

        rich_utils.rich_format_error(exc)
    else:
        exc.show()


def _show_abort() -> None:
    """Report an abort exactly as Typer's standalone mode does."""
    if typer.core.HAS_RICH and app.rich_markup_mode is not None:
        from typer import rich_utils

        rich_utils.rich_abort_error()
    else:
        typer.echo("Aborted!", err=True)


def run(argv: list[str]) -> int:
    """Run `gw` over *argv* and return its exit code.

    Typer runs in non-standalone mode so this function sees every outcome: under
    `--json` a usage error is a `usage` envelope, an abort or an interrupt (Ctrl-C,
    exit 130) a `refused` one, and an uncaught exception an `internal` one (with its
    traceback in the payload) -- or, when the command already emitted its document,
    the traceback on stderr; otherwise the output is exactly what Typer's standalone
    mode would print, and an uncaught exception propagates.

    Each call starts from a reset JSON mode, so an earlier in-process call cannot leak
    into a usage error raised before the root callback runs. `run()` owns the end of
    the `--json` capture (`json_output.deferred_cleanup`): collected and captured lines
    reach an envelope built here even though the command context closed first, and the
    capture is always stopped, even when that context never closed (a parameter after
    `--json` failed to parse).
    """
    json_cli.reset_json_mode()
    with json_cli.deferred_cleanup():
        return _run(argv)


def _run(argv: list[str]) -> int:
    try:
        rv = app(args=argv, prog_name="gw", standalone_mode=False)
        code = rv if isinstance(rv, int) else 0
        if code == _INTERRUPTED and _wants_json(argv) and not json_cli.emitted():
            # Typer turns KeyboardInterrupt into Exit(130) and prints nothing.
            _emit_envelope(argv, reason="refused", message="Interrupted", exit_code=code, payload=None)
        return code
    except ClickException as exc:
        if _wants_json(argv):
            _emit_envelope(argv, reason="usage", message=exc.format_message(), exit_code=exc.exit_code, payload=None)
        else:
            _show_human(exc)
        return exc.exit_code
    except Abort:
        if _wants_json(argv):
            _emit_envelope(argv, reason="refused", message="Aborted!", exit_code=1, payload=None)
        else:
            _show_abort()
        return 1
    except Exception as exc:
        if not _wants_json(argv):
            raise
        if isinstance(exc, click.ClickException):
            # Real click's, not typer's fork: only a command body raises one.
            _emit_envelope(argv, reason="usage", message=exc.format_message(), exit_code=exc.exit_code, payload=None)
            return exc.exit_code
        if json_cli.emitted():
            # The document is out, so no envelope can follow it: the traceback goes to
            # stderr instead (through the capture, which `stop()` replays).
            traceback.print_exc()
            return 1
        _emit_envelope(
            argv,
            reason="internal",
            message=f"{type(exc).__name__}: {exc}",
            exit_code=1,
            payload={"traceback": traceback.format_exc()},
        )
        return 1


def main() -> None:  # pragma: no cover -- crosses a process boundary; see test_main_envelopes.py
    """The `gw` console script. Configures the process, then hands off to `run`."""
    force_lf_newlines(sys.stdout, sys.stderr)
    sys.exit(run(sys.argv[1:]))


if __name__ == "__main__":  # pragma: no cover -- exercised via the `gw` console script
    main()
