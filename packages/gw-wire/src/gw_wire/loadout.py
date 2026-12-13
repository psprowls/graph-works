"""Loadout projections: findings and the listing, as plain JSON data.

One section per verb, each appending its own `*_payload` functions below the shared
helpers (`finding_payload`, `_loadout_entry`) so verbs are added without editing each
other's code.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from loadouts_io import Finding, LaunchMaterial, Loadout, LoadoutListing, Resolution, ResolvedLoadout, Source

from gw_wire.jsonable import jsonable

#: What stands in for an `env` value in a read projection; the launch material holds the real one.
MASKED_ENV_VALUE = "<set>"

# --- shared helpers ---------------------------------------------------------------


def finding_payload(finding: Finding) -> dict[str, object]:
    return {"severity": finding.severity, "message": finding.message, "file": str(finding.file)}


def _loadout_entry(item: Loadout) -> dict[str, object]:
    return {
        "name": item.name,
        "label": item.label,
        "description": item.description,
        "icon": item.icon,
        "color": item.color,
        "agent": item.agent,
        "layer": item.layer,
        "path": str(item.path),
        "has_errors": item.has_errors,
        "findings": [finding_payload(finding) for finding in item.findings],
    }


# --- list -------------------------------------------------------------------------


def loadout_list_payload(listing: LoadoutListing) -> dict[str, object]:
    return {
        "loadouts": [_loadout_entry(item) for item in listing.loadouts],
        "findings": [finding_payload(finding) for finding in listing.findings],
    }


# --- show -------------------------------------------------------------------------


def source_payload(source: Source) -> dict[str, object]:
    return {"kind": source.kind, "file": source.file, "layer": source.layer, "parent": source.parent}


def _masked_values(values: Mapping[str, object]) -> dict[str, object]:
    """The resolved values as plain data, each `env` value replaced by `MASKED_ENV_VALUE`."""
    plain = {key: jsonable(value) for key, value in values.items()}
    env = plain.get("env")
    if isinstance(env, dict):
        plain["env"] = dict.fromkeys(env, MASKED_ENV_VALUE)
    return plain


def resolved_loadout_payload(resolved: ResolvedLoadout) -> dict[str, object]:
    """The resolved loadout as plain data. `env` values are masked: the launch material carries them."""
    return {
        "name": resolved.name,
        "layer": resolved.layer,
        "agent": resolved.agent,
        "values": _masked_values(resolved.values),
        "sources": {key: source_payload(source) for key, source in resolved.sources.items()},
        "entry_sources": {
            key: {entry: source_payload(source) for entry, source in entries.items()}
            for key, entries in resolved.entry_sources.items()
        },
        "content_hash": resolved.content_hash,
        "findings": [finding_payload(finding) for finding in resolved.findings],
    }


def loadout_show_payload(resolution: Resolution, rendering_warnings: Sequence[str] = ()) -> dict[str, object]:
    resolved = resolution.resolved
    return {
        "ok": resolution.ok,
        "resolved": None if resolved is None else resolved_loadout_payload(resolved),
        "findings": [finding_payload(finding) for finding in resolution.findings],
        "rendering_warnings": list(rendering_warnings),
    }


# --- validate ---------------------------------------------------------------------


def loadout_validate_payload(findings: Sequence[Finding]) -> dict[str, object]:
    errors = sum(1 for finding in findings if finding.is_error)
    return {
        "ok": errors == 0,
        "errors": errors,
        "warnings": len(findings) - errors,
        "findings": [finding_payload(finding) for finding in findings],
    }


# --- launch material --------------------------------------------------------------


def launch_material_payload(material: LaunchMaterial) -> dict[str, object]:
    return {
        "args": list(material.args),
        "plugin_dirs": list(material.plugin_dirs),
        "settings": jsonable(material.settings),
        "env": dict(material.env),
        "warnings": list(material.warnings),
    }


def loadout_resolve_payload(
    resolved: ResolvedLoadout, material: LaunchMaterial, *, restored: bool
) -> dict[str, object]:
    """The reply of a resolve for launch: material and resolved values apart, plus the snapshot hash.

    `restored` is true when the values came from a launch snapshot rather than the loadout files.
    """
    return {
        "snapshot_hash": resolved.content_hash,
        "restored": restored,
        "launch": launch_material_payload(material),
        "resolved": resolved_loadout_payload(resolved),
    }


def loadout_resolve_refusal_payload(findings: Sequence[Finding]) -> dict[str, object]:
    """The payload of a refused resolve for launch: the findings that stopped it."""
    return {"ok": False, "findings": [finding_payload(finding) for finding in findings]}


__all__ = [
    "finding_payload",
    "launch_material_payload",
    "loadout_list_payload",
    "loadout_resolve_payload",
    "loadout_resolve_refusal_payload",
    "loadout_show_payload",
    "loadout_validate_payload",
    "resolved_loadout_payload",
    "source_payload",
]
