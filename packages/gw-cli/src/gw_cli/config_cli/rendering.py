"""Deterministic output for `gw config`; no path discovery or domain work.

Each `show_*` writes one result: under `--json` its wire projection through
`json_output.emit`, otherwise the matching `render_*` human text.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import typer
from config_io import Resolved
from gw_kernel.hooks import HooksResult
from gw_kernel.workspace.work_schemas import SchemaRefreshPlan, SchemaRefreshResult
from gw_wire.config import (
    hooks_payload,
    projection_payload,
    resolved_list_payload,
    resolved_payload,
    schema_refresh_payload,
)

from gw_cli.json_output import emit, emit_items


def show_projection(path: Path, *, json_output: bool) -> None:
    """Write the path returned by `write_projection`."""
    if json_output:
        emit(projection_payload(path))
    else:
        typer.echo(render_projection(path))


def render_projection(path: Path) -> str:
    """Render the path returned by `write_projection`."""
    return f"[ok] projection: {path}"


def show_schema_refresh(plan: SchemaRefreshPlan, result: SchemaRefreshResult | None, *, json_output: bool) -> None:
    """Write a schema refresh preview or its applied result."""
    if json_output:
        emit(schema_refresh_payload(plan, result))
    else:
        typer.echo(render_schema_refresh(plan, result))


def render_schema_refresh(plan: SchemaRefreshPlan, result: SchemaRefreshResult | None) -> str:
    """Render a schema refresh preview or its applied result."""
    lines: list[str] = []
    for write in plan.writes:
        lines.append(f"+ {write.relative} (create)" if write.before is None else f"~ {write.relative} (replace)")
        if write.diff:
            lines.append(write.diff.rstrip("\n"))
    for refusal in plan.refusals:
        lines.append(f"! {refusal.relative} refused ({refusal.reason}): {refusal.detail}")
        if refusal.diff:
            lines.append(refusal.diff.rstrip("\n"))
    lines.append(f"= {len(plan.skipped)} current")
    if plan.provenance is not None:
        lines.append("+ provenance")
    if result is None:
        lines.append("preview only; re-run with --apply to write")
        if any(refusal.reason in ("edited", "unrecorded") for refusal in plan.refusals):
            lines.append("edited/unrecorded files need --force after review")
        if any(refusal.reason == "unsafe" for refusal in plan.refusals):
            lines.append("repair unsafe targets or their parents, then re-run the preview; force cannot bypass them")
    else:
        lines.append(f"[ok] wrote {len(result.written)} file(s)")
        if result.commit is not None:
            lines.append(f"commit: {result.commit.status} {result.commit.sha or result.commit.reason or ''}".rstrip())
    return "\n".join(lines)


def show_resolved(result: Resolved, *, json_output: bool, notices: Sequence[str] | None = None) -> None:
    """Write one effective value, plain or as the wire projection.

    With *notices* (`gw config set` only), the JSON payload gains a `notices`
    array, empty when there are none, and text mode writes each to stderr.
    """
    if json_output:
        payload = resolved_payload(result)
        if notices is not None:
            payload["notices"] = list(notices)
        emit(payload)
    else:
        typer.echo(render_resolved(result))
        for notice in notices or ():
            typer.echo(notice, err=True)


def render_resolved(result: Resolved) -> str:
    """Render one effective value as plain text."""
    lines = [f"{result.key} = {result.value!r}  (origin: {result.origin})"]
    if result.shadowed is not None and result.entry.env_var is not None and result.origin == "env":
        lines.append(f"  note: manifest value {result.shadowed!r} is shadowed by ${result.entry.env_var}")
    elif result.origin == "local" and result.shadowed is not None:
        lines.append(f"  note: workspace.yaml value {result.shadowed!r} is shadowed by workspace.local.yaml")
    elif result.origin == "workflow-local" and result.shadowed is not None:
        lines.append(f"  note: workflow file value {result.shadowed!r} is shadowed by its .local sibling")
    return "\n".join(lines)


def show_resolved_list(results: Sequence[Resolved], *, json_output: bool) -> None:
    """Write every catalog row; the JSON document is `{items, warnings}`, so
    warnings collected under `--json` have somewhere to go (D-003)."""
    if json_output:
        emit_items(resolved_list_payload(results))
    else:
        typer.echo(render_resolved_list(results))


def render_resolved_list(results: Sequence[Resolved]) -> str:
    """Render every catalog row, retaining concrete wildcard expansions."""
    lines: list[str] = []
    for result in results:
        # A fourth origin with no entry here is a KeyError at render time, not
        # a missing glyph — which is why the two move in the same change.
        marker = {"env": "*", "local": "~", "workflow-local": "~", "manifest": "+", "workflow": "+", "default": " "}[
            result.origin
        ]
        lines.append(f"{marker} {result.key} = {result.value!r}  [{result.origin}; default {result.entry.default!r}]")
        lines.append(f"    {result.entry.description}")
    return "\n".join(lines)


def show_hooks(result: HooksResult, *, json_output: bool) -> None:
    """Write the typed core hook result without inspecting settings content."""
    if json_output:
        emit(hooks_payload(result))
    else:
        typer.echo(render_hooks(result))


def render_hooks(result: HooksResult) -> str:
    """Render the typed core hook result as plain text."""
    lines = [f"[ok] {result.settings_path}"]
    lines.extend(f"  added: {script}" for script in result.added)
    lines.extend(f"  removed: {script}" for script in result.removed)
    lines.extend(f"  updated: {script}" for script in result.updated)
    lines.extend(f"  already registered: {script}" for script in result.skipped)
    return "\n".join(lines)
