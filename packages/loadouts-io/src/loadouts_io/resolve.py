"""Resolve a loadout (seam 1): final values, the source of each, findings and a content hash.

A loadout resolves to its own file's values laid over its ancestors' (`extends`), with
overrides laid over those. A source can name the parent a value was inherited from, and list
and `env` values carry a source per entry.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from loadouts_io.extends import parent_of
from loadouts_io.fields import LIST_FIELDS, PluginEntry
from loadouts_io.findings import Finding, error
from loadouts_io.load import load_loadouts
from loadouts_io.loadout import Agent, Layer, Loadout

SourceKind = Literal["file", "parent", "override"]

#: Fields that steer resolution rather than being values of the resolved loadout.
_NOT_VALUES: frozenset[str] = frozenset({"extends", "replace"})

_EMPTY: Mapping[str, object] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Source:
    """Where one resolved value came from.

    `file` kind: the file that set it (`file` is its name inside the loadouts folder, `layer`
    its layer). `parent` kind: inherited from the loadout `parent`, with that parent's `file`
    and `layer`. `override` kind: a caller override, with none of the other parts.
    """

    kind: SourceKind
    file: str | None = None
    layer: Layer | None = None
    parent: str | None = None


@dataclass(frozen=True, slots=True)
class Overrides:
    """The only values a caller may override. The agent is never overridable."""

    model: str | None = None
    effort: str | None = None
    initial_prompt: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedLoadout:
    """A loadout's final values, where each came from, and a hash of the values."""

    name: str
    layer: Layer
    agent: Agent
    #: Field name to final value, only for fields that are set.
    values: Mapping[str, object]
    #: Field name to the source of its value; the same keys as `values`.
    sources: Mapping[str, Source]
    #: For a list field or `env`: field name to entry (the entry text, or the `env` name) to
    #: the source of that entry.
    entry_sources: Mapping[str, Mapping[str, Source]]
    #: The final `plugins` list in order, each entry resolved against the file that declared
    #: it. Not part of the content hash; `values["plugins"]` keeps the raw entries.
    plugins: tuple[PluginEntry, ...]
    findings: tuple[Finding, ...]
    #: SHA-256 hex digest of `canonical_form`.
    content_hash: str


@dataclass(frozen=True, slots=True)
class Resolution:
    """The outcome of resolving: a resolved loadout, or the findings that stopped it."""

    resolved: ResolvedLoadout | None
    findings: tuple[Finding, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return self.resolved is not None


def resolve_loadout(
    directory: Path | str,
    name: str,
    overrides: Overrides | None = None,
) -> Resolution:
    """Resolve loadout `name` in `directory`; never raises for a content reason."""
    folder = Path(directory)
    listing = load_loadouts(folder)
    item = listing.get(name)
    if item is None:
        return Resolution(None, (error(f"no loadout named {name!r}", folder),))
    if item.has_errors or item.agent is None:
        return Resolution(None, item.findings)
    chain = _chain(item, listing.get)
    return Resolution(_resolve(item, chain, item.agent, overrides or Overrides()), item.findings)


def _chain(item: Loadout, lookup: Callable[[str], Loadout | None]) -> list[Loadout]:
    """The loadout and its ancestors, root first. Loading has already refused cycles."""
    chain = [item]
    seen = {item.path}
    parent = parent_of(item, lookup)
    while parent is not None and parent.path not in seen:
        chain.append(parent)
        seen.add(parent.path)
        parent = parent_of(parent, lookup)
    chain.reverse()
    return chain


def _resolve(item: Loadout, chain: list[Loadout], agent: Agent, overrides: Overrides) -> ResolvedLoadout:
    values: dict[str, object] = {}
    sources: dict[str, Source] = {}
    entry_sources: dict[str, dict[str, Source]] = {}
    plugins: list[PluginEntry] = []
    for node in chain:
        if node.path == item.path:
            source = Source("file", file=node.path.name, layer=node.layer)
        else:
            source = Source("parent", file=node.path.name, layer=node.layer, parent=node.name)
        _merge(node, source, values, sources, entry_sources, plugins)

    for key in ("model", "effort", "initial_prompt"):
        given = getattr(overrides, key)
        if given is not None:
            values[key] = given
            sources[key] = Source("override")

    return ResolvedLoadout(
        name=item.name,
        layer=item.layer,
        agent=agent,
        values=MappingProxyType(values),
        sources=MappingProxyType(sources),
        entry_sources=MappingProxyType({key: MappingProxyType(entries) for key, entries in entry_sources.items()}),
        plugins=tuple(plugins),
        findings=item.findings,
        content_hash=hashlib.sha256(canonical_form(values).encode("ascii")).hexdigest(),
    )


def _merge(
    node: Loadout,
    source: Source,
    values: dict[str, object],
    sources: dict[str, Source],
    entry_sources: dict[str, dict[str, Source]],
    plugins: list[PluginEntry],
) -> None:
    """Lay one file's fields over what its ancestors produced.

    A scalar replaces; a list adds the entries not already there; `env` merges its keys over;
    a field named in `replace` is first dropped, so the file's own value stands alone.
    """
    replaced = node.fields.get("replace")
    for key in replaced if isinstance(replaced, list) else ():
        values.pop(key, None)
        sources.pop(key, None)
        entry_sources.pop(key, None)
        if key == "plugins":
            plugins.clear()

    for key, value in node.fields.items():
        if key in _NOT_VALUES:
            continue
        if key in LIST_FIELDS and isinstance(value, list):
            inherited_list = values.get(key)
            merged = list(inherited_list) if isinstance(inherited_list, list) else []
            entries = entry_sources.setdefault(key, {})
            if key == "plugins":
                known = {_identity(entry) for entry in plugins}
                for text, entry in zip(value, node.plugins, strict=True):
                    if _identity(entry) not in known:
                        known.add(_identity(entry))
                        merged.append(text)
                        plugins.append(entry)
                        entries.setdefault(str(text), source)
            else:
                for text in value:
                    if str(text) not in entries:
                        merged.append(text)
                        entries[str(text)] = source
            values[key] = merged
        elif key == "env" and isinstance(value, dict):
            inherited = values.get(key)
            values[key] = {**(inherited if isinstance(inherited, dict) else {}), **value}
            entry_sources.setdefault(key, {}).update({str(name): source for name in value})
        else:
            values[key] = value
        sources[key] = source


def _identity(entry: PluginEntry) -> tuple[str, str]:
    return (entry.kind, str(entry.path) if entry.path is not None else entry.value)


def canonical_form(values: Mapping[str, object]) -> str:
    """The text the content hash is taken over.

    ASCII JSON with sorted keys and no whitespace, of `{"env": [sorted env names], "values":
    {every resolved value except env}}`. It holds no path, no source, no layer and no name, so
    it is the same on every host; `env` values are left out because the hash reaches the
    committed dispatch journal and a short secret could be found from it by trial.
    """
    env = values.get("env")
    names = sorted(str(entry) for entry in env) if isinstance(env, dict) else []
    rest = {key: value for key, value in values.items() if key != "env"}
    return json.dumps(
        {"env": names, "values": rest},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
