"""Human and JSON renderings of loadout results. One section per verb."""

from __future__ import annotations

import shlex
from collections.abc import Mapping, Sequence

import typer
from gw_kernel.workspace.loadouts import LoadoutShow
from gw_wire.loadout import loadout_list_payload, loadout_show_payload, loadout_validate_payload
from loadouts_io import Finding, LoadoutListing, Source

from gw_cli.json_output import emit, encode

# --- list -------------------------------------------------------------------------


def list_report(listing: LoadoutListing, *, json_output: bool) -> None:
    """Write the wire payload as JSON, or one line per loadout with its findings beneath."""
    if json_output:
        emit(loadout_list_payload(listing))
    else:
        typer.echo(list_text(listing))


def list_text(listing: LoadoutListing) -> str:
    if not listing.loadouts and not listing.findings:
        return "No loadouts."
    lines: list[str] = []
    for item in listing.loadouts:
        flag = "  ERRORS" if item.has_errors else ""
        lines.append(
            "  ".join(
                (
                    item.name,
                    item.label or "-",
                    item.description or "-",
                    item.agent or "-",
                    item.layer,
                )
            )
            + flag
        )
        lines.extend(_finding_line(finding) for finding in item.findings)
    lines.extend(_finding_line(finding) for finding in listing.findings)
    return "\n".join(lines)


# --- show -------------------------------------------------------------------------


def show_report(shown: LoadoutShow, *, json_output: bool) -> None:
    """Write the wire payload as JSON, or each resolved value with its source and the findings."""
    if json_output:
        emit(loadout_show_payload(shown.resolution, shown.rendering_warnings))
    else:
        typer.echo(show_text(shown))


def show_text(shown: LoadoutShow) -> str:
    resolved = shown.resolved
    if resolved is None:
        return "\n".join(["cannot resolve loadout:", *(_finding_line(finding) for finding in shown.findings)])
    lines = [f"{resolved.name} ({resolved.layer}, {resolved.agent})"]
    for key, value in resolved.values.items():
        entries = resolved.entry_sources.get(key)
        if entries is not None and isinstance(value, (list, dict)):
            lines.append(f"  {key}")
            for entry, source in entries.items():
                label = f"{entry}=<set>" if key == "env" else entry
                lines.append(f"    {label}  <- {_source_text(source)}")
        else:
            lines.append(f"  {key}: {value}  <- {_source_text(resolved.sources[key])}")
    lines.append(f"  hash: {resolved.content_hash}")
    lines.extend(_finding_line(finding) for finding in shown.findings)
    lines.extend(f"    warning: {message} (rendering)" for message in shown.rendering_warnings)
    return "\n".join(lines)


def _source_text(source: Source) -> str:
    if source.kind == "override":
        return "override"
    where = f"{source.file} ({source.layer})"
    return f"{where} via {source.parent}" if source.kind == "parent" else where


# --- launch -----------------------------------------------------------------------


def launch_refusal_text(name: str, findings: Sequence[Finding]) -> str:
    """Why a launch did not start: the loadout could not be resolved, with each finding beneath."""
    return "\n".join([f"cannot launch loadout {name!r}:", *(_finding_line(finding) for finding in findings)])


def preview_report(preview: Mapping[str, object], *, json_output: bool) -> None:
    """Write a launch preview (`loadout_launch_preview_payload`) as JSON, or as the text of the same content."""
    if json_output:
        emit(dict(preview))
    else:
        typer.echo(preview_text(preview))


def preview_text(preview: Mapping[str, object]) -> str:
    """Program, arguments, settings, environment names, folder and warnings: every value already masked."""
    args = preview["args"]
    settings = preview["settings"]
    env = preview["env"]
    warnings = preview["warnings"]
    assert isinstance(args, list)
    assert isinstance(env, dict)
    assert isinstance(warnings, list)
    lines = [f"program: {preview['program']}", f"args: {shlex.join(args)}"]
    if settings:
        lines.append(f"settings: {encode(settings)}")
    if env:
        lines.append(f"env: {', '.join(f'{name}={value}' for name, value in env.items())}")
    if preview["folder"] is not None:
        lines.append(f"folder: {preview['folder']}")
    lines.append(f"hash: {preview['snapshot_hash']}")
    lines.extend(f"warning: {warning}" for warning in warnings)
    return "\n".join(lines)


# --- validate ---------------------------------------------------------------------


def validate_report(findings: Sequence[Finding], *, json_output: bool) -> None:
    """Write the wire payload as JSON, or one line per finding and a count."""
    if json_output:
        emit(loadout_validate_payload(findings))
    else:
        typer.echo(validate_text(findings))


def validate_text(findings: Sequence[Finding]) -> str:
    if not findings:
        return "No findings."
    errors = sum(1 for finding in findings if finding.is_error)
    lines = [f"{finding.severity}: {finding.message} ({finding.file})" for finding in findings]
    lines.append(f"{errors} error(s), {len(findings) - errors} warning(s)")
    return "\n".join(lines)


def _finding_line(finding: Finding) -> str:
    return f"    {finding.severity}: {finding.message} ({finding.file.name})"
