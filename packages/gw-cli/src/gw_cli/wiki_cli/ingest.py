"""The root-level single-source ingest command."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import typer
from doc_wiki_okf.actors import producer_actor
from gw_kernel.workspace.config import load_workspace_config
from gw_kernel.workspace.errors import WorkspaceError
from gw_wiki.agent_substrate.roles import role_spec
from gw_wiki.ingest.commands import plan_ingest_brief, run_ingest_source, state_gate_adapter
from gw_wire.wiki import ingest_brief_payload, ingest_payload
from models_io import ModelsIoError

from gw_cli import exit_codes
from gw_cli.json_output import diagnostic, emit, json_option
from gw_cli.wiki_cli.errors import exit_error
from gw_cli.workspace_resolution import resolve_workspace


def _emit_human(payload: dict[str, object]) -> None:
    """Print the small, human-facing projection of a completed ingest."""
    typer.echo(f"Page: {payload['page']}")
    typer.echo(f"Copy: {payload['copy']}")
    for proposal in cast(list[dict[str, object]], payload["proposals"]):
        typer.echo(f"Proposal: {proposal['status']} {proposal['target']}")


def _emit_brief_human(payload: dict[str, object]) -> None:
    """Print the small, human-facing projection of a computed brief."""
    typer.echo(f"Title: {payload['title']}")
    typer.echo(f"Suggested summary path: {payload['suggested_summary_path']}")
    typer.echo(f"Merge mode: {payload['merge_mode']}")


def _emit_warnings(payload: dict[str, object]) -> None:
    """Keep renderer-derived degradation details off stdout."""
    for warning in cast(list[str], payload["warnings"]):
        diagnostic(f"Warning: {warning}")


def ingest(
    source: Path = typer.Option(..., "--source"),  # noqa: B008 -- Typer declares CLI options in defaults
    json_output: bool = json_option(),
    workspace: str = typer.Option("", "--workspace"),
    backend: str = typer.Option("", "--backend"),
) -> None:
    """Ingest one source into the initialized workspace."""
    layout = resolve_workspace(workspace)
    try:
        config = load_workspace_config(layout)
    except (OSError, ValueError) as exc:
        exit_error(str(exc), cause=exc)
    if not config.repos:
        exit_error("no repositories are configured", code=exit_codes.NOT_IN_GIT_REPO)

    backend_override = backend or None
    try:
        resolved_backend = role_spec("ingestor", layout=layout, backend_override=backend_override).backend
    except WorkspaceError as exc:
        exit_error(str(exc), cause=exc)

    if resolved_backend == "claude_code":
        try:
            brief = plan_ingest_brief(
                source,
                layout=layout,
                repo=config.repos[0].path,
                today=datetime.now(UTC).date(),
                state_gate=state_gate_adapter(config),
            )
        except (OSError, ValueError) as exc:
            exit_error(str(exc), cause=exc)
        payload = ingest_brief_payload(brief)
        if json_output:
            emit(payload)
        else:
            _emit_brief_human(payload)
        return

    now = datetime.now(UTC)
    try:
        result = asyncio.run(
            run_ingest_source(
                source,
                layout=layout,
                repo=config.repos[0].path,
                today=now.date(),
                at=now,
                by=producer_actor("gw-cli"),
                state_gate=state_gate_adapter(config),
                backend_override=backend_override,
            )
        )
    except (ModelsIoError, OSError, ValueError) as exc:
        exit_error(str(exc), cause=exc)

    payload = ingest_payload(result)
    if json_output:
        # The payload's own `warnings` carry them; nothing to restate.
        emit(payload)
    else:
        _emit_human(payload)
        _emit_warnings(payload)
    if not result.ok:
        exit_error("ingest was refused")
