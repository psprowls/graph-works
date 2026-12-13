"""The loadout and the listing that holds every loadout of a folder."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from loadouts_io.fields import PluginEntry
from loadouts_io.findings import Finding

Layer = Literal["shared", "local"]
Agent = Literal["claude", "codex"]

#: The agents a loadout may target, in documentation order.
KNOWN_AGENTS: tuple[Agent, ...] = ("claude", "codex")

#: Every frontmatter field a loadout file may carry.
KNOWN_FIELDS: frozenset[str] = frozenset(
    {
        "agent",
        "model",
        "effort",
        "output_style",
        "plugins",
        "disable_plugins",
        "disable_skills",
        "context_scripts",
        "initial_prompt",
        "permission_mode",
        "env",
        "settings",
        "label",
        "description",
        "icon",
        "color",
        "extends",
        "replace",
    }
)


@dataclass(frozen=True, slots=True)
class Loadout:
    """One loadout as read from one file. Nothing here is merged or resolved."""

    name: str
    layer: Layer
    path: Path
    #: `None` when the field is missing or not a known agent (an error finding says which).
    agent: Agent | None = None
    label: str | None = None
    description: str | None = None
    icon: str | None = None
    color: str | None = None
    #: Every known frontmatter field exactly as read. Field rules, resolution and
    #: rendering build on this; it is empty when the frontmatter is malformed.
    fields: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))
    findings: tuple[Finding, ...] = ()
    #: The accepted `plugins` entries in file order, each classified as a ref or a path
    #: with its resolved absolute path (relative paths resolve against this file's folder).
    plugins: tuple[PluginEntry, ...] = ()
    #: For a local loadout, the shared loadout of the same name it replaces as a
    #: whole file (the target of a shadow `extends`); otherwise `None`.
    shadowed: Loadout | None = None

    @property
    def local_only(self) -> bool:
        """A local file with no shared counterpart: it exists only on this machine."""
        return self.layer == "local" and self.shadowed is None

    @property
    def has_errors(self) -> bool:
        return any(f.is_error for f in self.findings)


@dataclass(frozen=True, slots=True)
class LoadoutListing:
    """Every loadout of a folder, sorted by name, plus the folder's own findings."""

    loadouts: tuple[Loadout, ...] = ()
    #: Findings about files that are not loadouts (a skipped file with an invalid name).
    findings: tuple[Finding, ...] = ()

    def get(self, name: str) -> Loadout | None:
        for loadout in self.loadouts:
            if loadout.name == name:
                return loadout
        return None
