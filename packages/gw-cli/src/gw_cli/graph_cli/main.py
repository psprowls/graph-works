"""`gw graph` — build, describe, find and export the code graph.

Four commands over `gw_kernel.graph.commands`, which already returns a
`GraphResult` carrying a stable exit code and two rendered strings. This module
resolves `--workspace` into a `GraphTarget`, calls the matching core function,
routes `output`/`error` to stdout/stderr, and exits `result.exit_code`. There is
no behavior here beyond routing (ADR 2026-08-13-command-modules rule 5).

Under `--json` (describe, find) the routing goes through the CLI-wide JSON
machinery instead: `output` -- core's compact single-line JSON -- leaves through
`json_output.emit_encoded`, and `error` becomes the refusal envelope on stdout
through `errors.exit_error`, so the merged stream is always one document.

Error prefixes are restyled by `errors.echo_error` at the CLI boundary (D-026).
"""

from __future__ import annotations

from pathlib import Path
from typing import Never

import typer
from gw_kernel.graph.commands import GraphResult, GraphTarget, graph_target
from gw_kernel.graph.commands import build as core_build
from gw_kernel.graph.commands import describe as core_describe
from gw_kernel.graph.commands import export as core_export
from gw_kernel.graph.commands import find as core_find
from gw_kernel.workspace.errors import WorkspaceConfigError

from gw_cli import exit_codes, json_output
from gw_cli.errors import echo_error, exit_error
from gw_cli.json_output import json_option
from gw_cli.workspace_resolution import resolve_workspace

graph_app = typer.Typer(name="graph", help="Code-graph queries.", no_args_is_help=True)


def _emit(result: GraphResult) -> None:
    """Route a result's two strings: `output` to stdout, `error` to stderr, never mixed.

    Under `--json`, `output` is emitted as the document and `error` exits as the
    refusal envelope (its reason defaulted from the exit code).
    """
    if json_output.json_mode():
        if result.output:
            json_output.emit_encoded(result.output)
        if result.error:
            exit_error(result.error, code=result.exit_code)
        return
    if result.output:
        typer.echo(result.output)
    if result.error:
        echo_error(result.error)


def _run(result: GraphResult) -> Never:
    """Emit *result* and end the current command with its exit code."""
    _emit(result)
    raise typer.Exit(code=result.exit_code)


def _resolve_target(workspace: str) -> GraphTarget:
    """`--workspace` -> `WorkspaceLayout` -> `GraphTarget`, or exit saying why not."""
    layout = resolve_workspace(workspace)
    try:
        return graph_target(layout)
    except WorkspaceConfigError as exc:
        exit_error(str(exc), code=exit_codes.GENERIC, cause=exc)


@graph_app.command("build")
def build(
    full: bool = typer.Option(False, "--full", help="Rebuild from scratch instead of refreshing."),
    only: str = typer.Option("", "--only", help="Build one member by its `workspace.yaml` `repositories` key."),
    workspace: str = typer.Option("", "--workspace", help="Workspace root."),
) -> None:
    """Build or refresh the code graph from the workspace's declared repositories."""
    target = _resolve_target(workspace)
    _run(core_build(target, full=full, only=only or None))


@graph_app.command("describe")
def describe(
    selector: str = typer.Argument("", help="What to describe. Omit to describe the repository."),
    kind: str = typer.Option("", "--kind", help="Entity kind. Omit to infer it from SELECTOR."),
    in_package: str = typer.Option("", "--in-package", help="Narrow inference to one package or app."),
    depth: int | None = typer.Option(None, "--depth", help="Containment-tree depth."),
    json_output: bool = json_option("Emit JSON instead of human text."),
    workspace: str = typer.Option("", "--workspace", help="Workspace root."),
) -> None:
    """Describe one graph entity, inferring its kind from SELECTOR when --kind is omitted."""
    target = _resolve_target(workspace)
    _run(
        core_describe(
            target,
            kind=kind or None,
            identifier=selector or None,
            depth=depth,
            in_package=in_package or None,
            fmt="json" if json_output else "human",
        )
    )


@graph_app.command("find")
def find(
    name: str = typer.Option("", "--name", help="Match nodes by name."),
    kind: str = typer.Option("", "--kind", help="Match nodes by kind."),
    in_package: str = typer.Option("", "--in-package", help="Match nodes inside one package or app."),
    json_output: bool = json_option("Emit JSON instead of human text."),
    workspace: str = typer.Option("", "--workspace", help="Workspace root."),
) -> None:
    """Find graph nodes by name, kind and/or containing package."""
    if not (name or kind or in_package):
        # Click's usage code, deliberately not exit_codes.STALE.
        exit_error("at least one of --name, --kind, --in-package required", code=2)
    target = _resolve_target(workspace)
    _run(
        core_find(
            target,
            name=name or None,
            kind=kind or None,
            in_package=in_package or None,
            fmt="json" if json_output else "human",
        )
    )


@graph_app.command("export")
def export(
    out: str = typer.Option("", "--out", help="Write GraphML here; omit or `-` to write to stdout."),
    workspace: str = typer.Option("", "--workspace", help="Workspace root."),
) -> None:
    """Export the whole graph as GraphML."""
    target = _resolve_target(workspace)
    _run(core_export(target, out=None if out in ("", "-") else Path(out)))
