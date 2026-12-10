"""The shared user-facing error writer and exit for every `gw` sub-app.

Every error exit delegates here. In human mode it writes one `Error:` line to
stderr; under the CLI-wide `--json` mode it writes the wire refusal envelope to
stdout instead (unless the command already emitted its document) and nothing to
stderr. Core's lowercase prefix is restyled at this CLI boundary (D-026).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Never

import typer
from gw_wire.errors import REASONS, error_envelope
from gw_wire.outcome import Outcome

from gw_cli import exit_codes, json_output

#: Core's own failure prefix, restyled onto the CLI's `Error:` (D-026).
_CORE_ERROR_PREFIX = "error: "


def _strip_core_prefix(message: str) -> str:
    if message.startswith(_CORE_ERROR_PREFIX):
        return message[len(_CORE_ERROR_PREFIX) :]
    return message


def echo_error(message: str) -> None:
    """Write one user-facing error line to stderr, restyling core's prefix."""
    typer.echo(f"Error: {_strip_core_prefix(message)}", err=True)


#: The envelope reason an `exit_error` names when its caller names none.
_DEFAULT_REASONS: dict[int, str] = {
    exit_codes.NOT_INITIALIZED: "workspace",
    exit_codes.SCHEMA_MISMATCH: "workspace",
    exit_codes.NOT_IN_GIT_REPO: "not-a-repo",
    exit_codes.AMBIGUOUS: "unresolved",
    2: "usage",
}


def default_reason(code: int) -> str:
    """The envelope reason for exit *code* when the caller names none: `refused` unless mapped."""
    return _DEFAULT_REASONS.get(code, "refused")


def exit_error(
    message: str,
    *,
    code: int = exit_codes.GENERIC,
    cause: BaseException | None = None,
    reason: str | None = None,
    payload: object = None,
) -> Never:
    """Report one user-facing error and stop the current Typer command.

    Under `--json`, the report is the refusal envelope on stdout -- skipped when
    the command already emitted its document -- and stderr gets nothing.
    Otherwise it is one `Error:` line on stderr. *reason* and *payload* only
    shape the envelope; *reason* defaults from *code* via `default_reason`.
    """
    if json_output.json_mode():
        if not json_output.emitted():
            json_output.emit(
                error_envelope(
                    command=json_output.command_name(),
                    reason=reason or default_reason(code),
                    message=_strip_core_prefix(message),
                    exit_code=code,
                    payload=payload,
                    warnings=json_output.collected(),
                )
            )
    else:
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
    """`exit_error` with a required, vocabulary-checked *reason* and an envelope *payload*.

    *json_mode* and *command* are deprecated and ignored: the CLI-wide `--json`
    mode and command path (`json_output`) decide both.
    """
    if reason not in REASONS:
        raise ValueError(f"{reason!r} is not in the closed reason vocabulary")
    exit_error(message, code=code, cause=cause, reason=reason, payload=payload)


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
