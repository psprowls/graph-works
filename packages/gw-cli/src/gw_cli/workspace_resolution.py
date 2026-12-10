"""`--workspace` resolution (D-002) — the first call every sub-app makes.

All precedence and discovery logic stays in core's `resolve()` (constraint 4: workspace knowledge
flows inward, never outward); this module only forwards and maps the one refusal core can raise to
this CLI's exit-code contract.
"""

from __future__ import annotations

import os
from pathlib import Path

from gw_kernel.workspace import discovery
from gw_kernel.workspace.errors import WorkspaceNotFound
from gw_kernel.workspace.layout import WorkspaceLayout

from gw_cli import exit_codes
from gw_cli.errors import exit_error


def resolve_workspace(workspace: str) -> WorkspaceLayout:
    """--workspace -> GRAPH_WORKS_DIR env -> cwd git walk-up, via core's resolve().

    Every sub-app declares `--workspace` identically and calls this first. When no
    workspace resolves at the target root it exits `NOT_INITIALIZED` through
    `exit_error`: an `Error:` line on stderr, or under `--json` the `workspace`
    refusal envelope on stdout.
    """
    try:
        return discovery.resolve(workspace=workspace or None, cwd=Path.cwd(), environ=os.environ)
    except WorkspaceNotFound as exc:
        exit_error(str(exc), code=exit_codes.NOT_INITIALIZED, cause=exc, reason="workspace")
