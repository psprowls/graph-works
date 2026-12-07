"""The shared user-facing error writer and exit for every `gw` sub-app.

All human error paths delegate here; JSON refusal policy stays with its caller.
Core's lowercase prefix is restyled at this CLI boundary (D-026).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Never

import typer
from gw_wire.errors import REASONS, error_envelope
from gw_wire.outcome import Outcome

from gw_cli import exit_codes
from gw_cli.json_output import encode

#: Core's own failure prefix, restyled onto the CLI's `Error:` (D-026).
_CORE_ERROR_PREFIX = "error: "


def echo_error(message: str) -> None:
    """Write one user-facing error line to stderr, restyling core's prefix."""
    if message.startswith(_CORE_ERROR_PREFIX):
        message = message[len(_CORE_ERROR_PREFIX) :]
    typer.echo(f"Error: {message}", err=True)


def exit_error(
    message: str,
    *,
    code: int = exit_codes.GENERIC,
    cause: BaseException | None = None,
) -> Never:
    """Write one user-facing error and stop the current Typer command."""
    echo_error(message)
    if cause is None:
        raise typer.Exit(code=code)
    raise typer.Exit(code=code) from cause


def fail(
    message: str,
    *,
    reason: str,
    json_mode: bool,
    command: str,
    payload: object = None,
    code: int = exit_codes.GENERIC,
    cause: BaseException | None = None,
) -> Never:
    """Emit the wire refusal envelope on stdout when *json_mode*, then exit via `exit_error`."""
    if reason not in REASONS:
        raise ValueError(f"{reason!r} is not in the closed reason vocabulary")
    if json_mode:
        typer.echo(
            encode(
                error_envelope(
                    command=command,
                    reason=reason,
                    message=message,
                    exit_code=code,
                    payload=payload,
                )
            )
        )
    exit_error(message, code=code, cause=cause)


def fail_on(
    outcome: Outcome,
    payload: Mapping[str, Any],
    *,
    json_mode: bool,
    command: str,
    refused: str,
    incomplete_apply: str,
    refused_reason: str = "refused",
) -> None:
    """Return when *outcome* is ok; otherwise `fail()` with its verdict as the reason.

    *refused_reason* lets a verb name a refusal more narrowly in the envelope; it
    never changes whether the verb fails. A projection that can produce any other
    verdict must not come here.
    """
    if outcome.verdict is None:
        return
    if outcome.verdict == "refused":
        fail(refused, reason=refused_reason, json_mode=json_mode, command=command, payload=payload)
    if outcome.verdict == "incomplete-apply":
        fail(incomplete_apply, reason=outcome.verdict, json_mode=json_mode, command=command, payload=payload)
    raise AssertionError(f"no message for {outcome.verdict}")
