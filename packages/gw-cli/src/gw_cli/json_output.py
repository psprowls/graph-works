"""The CLI-wide `--json` mode and the one encoder for every document it prints.

Projections live in `gw-wire` and return plain data; encoding is the
interface's job. `indent=2` is the CLI's long-standing, byte-pinned choice
(`tests/fixtures/json/`). Every `--json` document -- results, `cli.py`'s help
payload and `describe-surface` alike -- leaves through `emit`.

This module also tracks whether the current invocation is in JSON mode, and
under which command path: `json_option()`'s callback records both at parse
time, and the root callback resets them before each command parses.

Under `--json`, diagnostics do not go to stderr: `diagnostic()` collects them,
and `emit` merges the collected lines -- plus whatever `stderr_capture` caught
-- into the document's `warnings`. A line nothing merged (an array document,
no document at all, a diagnostic after the document) still reaches stderr: it
is never dropped.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import cast

import typer

from gw_cli import stderr_capture

_JSON_MODE: ContextVar[bool | None] = ContextVar("gw_json_mode", default=None)

#: Captured alongside `_JSON_MODE`, at the same `--json` parse-time seam --
#: `typer.Context`/`typer.CallbackParam` wrap this codebase's own vendored
#: click fork (`typer._click`), which keeps a context stack the real `click`
#: package's `get_current_context()` cannot see (see this package's AGENTS.md
#: "typer.core vs click" gotcha); capturing the path here, once, at a point
#: where the context is unambiguously available avoids relying on any such
#: lookup later, when a refusal is reported.
_COMMAND_NAME: ContextVar[str] = ContextVar("gw_command_name", default="")

#: This invocation's collected diagnostics, oldest first. A tuple, so the
#: default is never shared mutable state.
_COLLECTED: ContextVar[tuple[str, ...]] = ContextVar("gw_collected", default=())

#: True once `emit` has written this invocation's document.
_EMITTED: ContextVar[bool] = ContextVar("gw_emitted", default=False)

#: True while `cli.run()` wraps the invocation: it then owns the end-of-command
#: flush and capture stop, so a command context closing while an exception is
#: still propagating cannot spill lines `run()` is about to put in an envelope.
_CLEANUP_DEFERRED: ContextVar[bool] = ContextVar("gw_cleanup_deferred", default=False)


def _set_json_mode(ctx: typer.Context, param: typer.CallbackParam, value: bool) -> bool:
    """The shared `--json` option callback: records this invocation's mode
    and command path.

    Click invokes an option's callback even when the option is absent,
    passing the declared default -- so every command built with
    `json_option()` sets this var, to `True` or to `False`. A command that
    hand-rolls its own `--json` leaves it `None`. When `True`, it also starts
    `stderr_capture` and registers `finish` on the command's context -- a no-op
    when `cli.run()` owns the cleanup, the safety net when nothing wraps the call.
    """
    _root_name, _, rest = ctx.command_path.partition(" ")
    set_json_mode(value, rest)
    if value:
        # From here to the end of the command, stderr (fd 2 included) is
        # captured so it can move into the payload instead of the terminal.
        stderr_capture.start()
        ctx.call_on_close(_finish_unless_deferred)
    return value


def _finish_unless_deferred() -> None:
    if not _CLEANUP_DEFERRED.get():
        finish()


def finish() -> None:
    """End this invocation's `--json` side effects: unmerged diagnostics go into
    the capture, then `stderr_capture.stop` replays it to the real stderr. Safe
    to call twice, and outside JSON mode."""
    try:
        _flush_collected()
    finally:
        stderr_capture.stop()


@contextmanager
def deferred_cleanup() -> Iterator[None]:
    """Own the end-of-command cleanup for the length of the block, then `finish`.

    `cli.run()` wraps each invocation in this, so the command context's close
    callback does nothing and `run()`'s own handlers can still drain collected
    and captured lines into an envelope after the context has closed.
    """
    token = _CLEANUP_DEFERRED.set(True)
    try:
        yield
    finally:
        _CLEANUP_DEFERRED.reset(token)
        finish()


def set_json_mode(value: bool, command: str) -> None:
    """Record this invocation's JSON mode and command path (root name excluded)."""
    _JSON_MODE.set(value)
    _COMMAND_NAME.set(command)


def reset_json_mode() -> None:
    """Reset the per-invocation JSON-mode vars. Called from the root callback,
    which Click runs before the subcommand's own option parsing -- so this
    always executes before that command's `json_option()` callback."""
    _JSON_MODE.set(None)
    _COMMAND_NAME.set("")
    _COLLECTED.set(())
    _EMITTED.set(False)


def json_mode() -> bool | None:
    """This invocation's JSON mode; `None` means no `json_option()` ran."""
    return _JSON_MODE.get()


def command_name() -> str:
    """This invocation's command path without the root name, e.g. `work next`."""
    return _COMMAND_NAME.get()


def json_option(help: str | None = None) -> bool:
    """The one `--json` declaration every command must use.

    Replaces a hand-written `typer.Option(False, "--json", help=...)`: same
    surface (default `False`, same help text -- `None` where the declaration
    had none), plus the mode-tracking callback. Typed `bool` to match every call site's own
    `json_output: bool = ...` annotation -- `typer.Option()` itself is typed
    `Any` in typer's stubs.
    """
    return cast(bool, typer.Option(False, "--json", help=help, callback=_set_json_mode))


def emitted() -> bool:
    """True once `emit` has written this invocation's document."""
    return _EMITTED.get()


def collecting() -> bool:
    """True while a diagnostic would be collected rather than written: JSON
    mode, before the document is out."""
    return json_mode() is True and not emitted()


def diagnostic(line: str) -> None:
    """One diagnostic line: collected for the payload while `collecting()`,
    otherwise written to stderr exactly as given."""
    if collecting():
        _COLLECTED.set((*_COLLECTED.get(), line))
    else:
        typer.echo(line, err=True)


def collected() -> list[str]:
    """The collected diagnostics, then what `stderr_capture` caught since its
    last drain. Clears the collector: each line is handed out once."""
    lines = [*_COLLECTED.get(), *stderr_capture.drain()]
    _COLLECTED.set(())
    return lines


def _flush_collected() -> None:
    """Write diagnostics nothing merged to stderr, so none is dropped."""
    lines = _COLLECTED.get()
    _COLLECTED.set(())
    for line in lines:
        typer.echo(line, err=True)


def _with_warnings(payload: dict[str, object], lines: list[str]) -> dict[str, object]:
    """*payload* with *lines* appended to its `warnings` (created last when absent).

    A line the payload's `warnings` already carries is not repeated: renderers
    warn a payload's own warnings before emitting it.
    """
    existing = payload.get("warnings")
    current = list(existing) if isinstance(existing, list) else []
    return {**payload, "warnings": [*current, *(line for line in lines if line not in current)]}


def encode(payload: object) -> str:
    """Encode *payload* exactly as every `--json` result has always been encoded."""
    return json.dumps(payload, indent=2)


def emit(payload: object) -> None:
    """One JSON document on stdout, and nothing else.

    An object document gains this invocation's collected lines in its
    `warnings`; with none collected, it is written byte-for-byte as given. An
    array document has nowhere to put them, so they are left for stderr.
    """
    if isinstance(payload, dict):
        lines = collected()
        if lines:
            payload = _with_warnings(payload, lines)
    typer.echo(encode(payload))
    _EMITTED.set(True)


def emit_encoded(document: str) -> None:
    """Emit a document a lower layer already encoded, keeping its bytes.

    The `gw graph describe/find` path: core renders compact single-line JSON,
    which is written as given unless lines were collected and the document is
    an object, in which case it is re-encoded -- still compact -- with them in
    its `warnings`. An array document (or text that does not decode) leaves
    them for stderr, as `emit` does.
    """
    if _COLLECTED.get() or stderr_capture.active():
        try:
            payload: object = json.loads(document)
        except json.JSONDecodeError:
            payload = None  # Not ours to fix: written as given, its lines left for stderr.
        if isinstance(payload, dict):
            lines = collected()
            if lines:
                document = json.dumps(_with_warnings(payload, lines))
    typer.echo(document)
    _EMITTED.set(True)


def emit_items(items: Sequence[object]) -> None:
    """Emit a list result as `{"items": [...], "warnings": [...]}`.

    The CLI's envelope for a command whose projection is an array (D-003): a
    bare array has nowhere to put collected warnings, so the CLI wraps it --
    `items` first, `warnings` always present -- while the projection itself,
    and gw-serve's use of it, stay the array.
    """
    # The CLI's own `{items, warnings}` envelope (D-003), outside gw-wire: gw-serve keeps the bare array.
    payload: dict[str, object] = {"items": list(items), "warnings": []}
    emit(payload)
