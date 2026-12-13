"""Loadouts: read a folder of agent launch profiles into a listing."""

from __future__ import annotations

from loadouts_io.fields import LIST_FIELDS, PluginEntry
from loadouts_io.findings import Finding, Severity
from loadouts_io.launch_arguments import (
    SettingsArgumentError,
    insert_arguments,
    join_launch,
    loadout_arguments,
    merge_settings,
    parse_settings_object,
    take_settings_argument,
)
from loadouts_io.load import load_loadouts, validate_loadouts
from loadouts_io.loadout import (
    KNOWN_AGENTS,
    KNOWN_FIELDS,
    Agent,
    Layer,
    Loadout,
    LoadoutListing,
)
from loadouts_io.render import LaunchMaterial, render_launch, render_resume
from loadouts_io.resolve import (
    Overrides,
    Resolution,
    ResolvedLoadout,
    Source,
    canonical_form,
    resolve_loadout,
)
from loadouts_io.snapshot import is_content_hash, restore_snapshot, snapshot_data

__version__ = "0.1.0"

__all__ = [
    "KNOWN_AGENTS",
    "KNOWN_FIELDS",
    "LIST_FIELDS",
    "Agent",
    "Finding",
    "LaunchMaterial",
    "Layer",
    "Loadout",
    "LoadoutListing",
    "Overrides",
    "PluginEntry",
    "Resolution",
    "ResolvedLoadout",
    "SettingsArgumentError",
    "Severity",
    "Source",
    "canonical_form",
    "insert_arguments",
    "is_content_hash",
    "join_launch",
    "load_loadouts",
    "loadout_arguments",
    "merge_settings",
    "parse_settings_object",
    "render_launch",
    "render_resume",
    "resolve_loadout",
    "restore_snapshot",
    "snapshot_data",
    "take_settings_argument",
    "validate_loadouts",
]
