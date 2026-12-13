"""`gw loadout` — read the workspace's loadouts. Read-only.

ADR 2026-08-13-command-modules: each verb resolves the workspace, calls the kernel adapter
(`gw_kernel.workspace.loadouts`), and prints; `loadouts-io` owns the logic and gw-wire the
JSON projection. One function per verb, each with its own rendering function in
`rendering.py`, so verbs are added by appending.
"""

from __future__ import annotations

import typer
from gw_kernel.workspace.loadouts import Overrides, run_loadout_list, run_loadout_show, run_loadout_validate

from gw_cli import exit_codes
from gw_cli.json_output import json_option
from gw_cli.loadout_cli import rendering
from gw_cli.workspace_resolution import resolve_workspace

loadout_app = typer.Typer(
    name="loadout",
    help="Agent launch profiles (loadouts) kept in this workspace's loadouts folder.",
    no_args_is_help=True,
)

_WORKSPACE_OPTION = typer.Option(
    "", "--workspace", help="Workspace path (default: GRAPH_WORKS_DIR, then cwd discovery)."
)
_JSON_OPTION = json_option("Emit machine-readable JSON.")


@loadout_app.command("list")
def list_loadouts(
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """List every loadout: name, label, description, agent, layer and findings."""
    listing = run_loadout_list(resolve_workspace(workspace))
    rendering.list_report(listing, json_output=json_output)


@loadout_app.command("show")
def show_loadout(
    name: str = typer.Argument(..., help="Loadout name."),
    model: str | None = typer.Option(None, "--model", help="Override the loadout's model."),
    effort: str | None = typer.Option(None, "--effort", help="Override the loadout's effort."),
    initial_prompt: str | None = typer.Option(None, "--initial-prompt", help="Replace the loadout's initial prompt."),
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Show a loadout's resolved values, the source of each one and its findings."""
    shown = run_loadout_show(
        resolve_workspace(workspace),
        name,
        Overrides(model=model, effort=effort, initial_prompt=initial_prompt),
    )
    rendering.show_report(shown, json_output=json_output)
    if not shown.ok:
        raise typer.Exit(code=exit_codes.GENERIC)


@loadout_app.command("validate")
def validate(
    workspace: str = _WORKSPACE_OPTION,
    json_output: bool = _JSON_OPTION,
) -> None:
    """Check every loadout in both layers; exit non-zero when any finding is an error."""
    findings = run_loadout_validate(resolve_workspace(workspace))
    rendering.validate_report(findings, json_output=json_output)
    if any(finding.is_error for finding in findings):
        raise typer.Exit(code=exit_codes.GENERIC)
