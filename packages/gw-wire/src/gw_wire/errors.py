"""The refusal envelope every interface emits: `gw work --json` and gw-serve.

Moved verbatim from `gw_cli.work_cli.rendering` so the CLI and the
sidecar cannot disagree about its shape. No success projection carries a
top-level `error` key, so `"error" in doc` is a collision-free discriminator.
"""

from __future__ import annotations

from collections.abc import Sequence

#: The closed `reason` vocabulary (D-004 §3.2). A new exit site picks one
#: deliberately -- there is no catch-all.
REASONS: frozenset[str] = frozenset(
    {
        "refused",
        "incomplete-apply",
        "conflict",
        "attempt-mismatch",
        "incomplete",
        "usage",
        "workspace",
        "unresolved",
        "not-a-repo",
        "io",
        # serve's apply: the re-planned digest differs from the one the
        # client saw, or the plan's `as_of` is outside the window.
        "stale-plan",
        # `gw_cli.cli.main()` only: an uncaught exception under `--json`.
        # gw-serve never emits it.
        "internal",
    }
)


def error_envelope(
    *,
    command: str,
    reason: str,
    message: str,
    exit_code: int,
    payload: object,
    warnings: Sequence[str] = (),
) -> dict[str, object]:
    """The single-key, structurally unmistakable refusal document.

    *warnings* -- the diagnostics a `--json` command collected before it
    refused -- appear as `error.warnings` only when there are any, so every
    envelope without them keeps its exact shape.
    """
    if reason not in REASONS:
        raise ValueError(f"{reason!r} is not in the closed reason vocabulary")
    error: dict[str, object] = {
        "command": command,
        "reason": reason,
        "message": message,
        "exit_code": exit_code,
        "payload": payload,
    }
    if warnings:
        error["warnings"] = list(warnings)
    return {"error": error}
