"""The root-level text query command."""

from __future__ import annotations

import asyncio

import typer
from gw_kernel.workspace.errors import QueryError, WorkspaceError
from gw_wiki.agent_substrate.roles import role_spec
from gw_wiki.query.commands import (
    MAX_TOP_K,
    MIN_TOP_K,
    brief_embedder,
    default_embedder,
    plan_query_brief,
    run_query,
)
from gw_wire.wiki import query_brief_payload, query_payload
from models_io import ModelsIoError

from gw_cli.json_output import diagnostic, emit, json_option
from gw_cli.wiki_cli.errors import exit_error
from gw_cli.workspace_resolution import resolve_workspace


def query(
    query_text: str = typer.Option(..., "--query"),
    limit: int = typer.Option(5, "--limit", min=MIN_TOP_K, max=MAX_TOP_K),
    backend: str = typer.Option(None, "--backend"),
    page: str = typer.Option("", "--page", help="Pin this page first, then its matching links (brief backend only)."),
    json_output: bool = json_option(),
    workspace: str = typer.Option("", "--workspace"),
) -> None:
    """Answer one text query against the initialized workspace."""
    layout = resolve_workspace(workspace)
    try:
        resolved_backend = role_spec("query_orchestrator", layout=layout, backend_override=backend).backend
    except (KeyError, WorkspaceError) as exc:
        exit_error(str(exc), cause=exc)

    if resolved_backend == "claude_code":
        try:
            brief = plan_query_brief(query_text, layout, embedder=brief_embedder(), top_k=limit, page=page or None)
        except (ModelsIoError, OSError, QueryError, ValueError) as exc:
            exit_error(str(exc), cause=exc)
        if brief.refusal is not None:
            exit_error(f"unknown page {page!r}")
        if not json_output:
            # Under --json they ride in the payload's `warnings`.
            for warning in brief.warnings:
                diagnostic(f"Warning: {warning}")
        if json_output:
            emit(query_brief_payload(brief))
        else:
            typer.echo(f"Query: {brief.query}")
            for hit in brief.top_pages:
                typer.echo(f"- {hit.path}")
        return

    if page:
        exit_error("--page needs the brief backend (claude_code)")
    try:
        embedder = default_embedder()
    except (ModelsIoError, OSError) as exc:
        exit_error(str(exc), cause=exc)

    try:
        result = asyncio.run(run_query(query_text, layout, embedder=embedder, top_k=limit))
    except (ModelsIoError, OSError, QueryError, ValueError) as exc:
        exit_error(str(exc), cause=exc)

    if json_output:
        emit(query_payload(result))
    else:
        typer.echo(result.answer)
        typer.echo()
        typer.echo("Citations:")
        for citation in result.citations:
            typer.echo(f"- {citation}")
    if result.fallback_error and not json_output:
        # Under --json it rides in the payload's `fallback_error`.
        diagnostic(f"Warning: query fallback: {result.fallback_error}")
