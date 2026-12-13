"""The plain-data form of a resolved loadout, and its inverse: what a launch snapshot stores.

`snapshot_data` turns a `ResolvedLoadout` into JSON-native data (dicts, lists, strings, numbers,
booleans, `None`) and `restore_snapshot` turns that data back into an equal `ResolvedLoadout`.
Both cover every field of `ResolvedLoadout`; a field added to it without being added here fails
`tests/test_snapshot.py`. The data holds values and sources, never rendered arguments, so a
rendering fix applies to a session resumed from it. It holds `env` values: the caller decides
where it may be written.

`restore_snapshot` never raises: data of any shape that is not a snapshot gives `None`
("not usable"). A value that is not JSON-native (a YAML date, say) is stored as its text.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final, cast, get_args

from loadouts_io.fields import PluginEntry
from loadouts_io.findings import Finding
from loadouts_io.loadout import KNOWN_AGENTS, Agent, Layer
from loadouts_io.resolve import ResolvedLoadout, Source, SourceKind

#: Bumped when the plain form changes shape; a snapshot of another version is not usable.
SNAPSHOT_VERSION: Final = 1

_HASH = re.compile(r"[0-9a-f]{64}")


def is_content_hash(text: object) -> bool:
    """Whether `text` is a well-formed content hash: 64 lowercase hex digits."""
    return isinstance(text, str) and _HASH.fullmatch(text) is not None


def snapshot_data(resolved: ResolvedLoadout) -> dict[str, object]:
    """`resolved` as JSON-native data. Keys are the field names of `ResolvedLoadout` plus `version`."""
    return {
        "version": SNAPSHOT_VERSION,
        "name": resolved.name,
        "layer": resolved.layer,
        "agent": resolved.agent,
        "values": {key: _plain(value) for key, value in resolved.values.items()},
        "sources": {key: _source_data(source) for key, source in resolved.sources.items()},
        "entry_sources": {
            key: {entry: _source_data(source) for entry, source in entries.items()}
            for key, entries in resolved.entry_sources.items()
        },
        "plugins": [
            {"kind": plugin.kind, "value": plugin.value, "path": None if plugin.path is None else str(plugin.path)}
            for plugin in resolved.plugins
        ],
        "findings": [
            {"severity": finding.severity, "message": finding.message, "file": str(finding.file)}
            for finding in resolved.findings
        ],
        "content_hash": resolved.content_hash,
    }


def restore_snapshot(data: object) -> ResolvedLoadout | None:
    """The resolved loadout `data` describes, or `None` when it is not usable. Never raises."""
    try:
        return _restore(data)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _restore(data: object) -> ResolvedLoadout | None:
    if not isinstance(data, dict) or data.get("version") != SNAPSHOT_VERSION:
        return None
    name, layer, agent, content_hash = data["name"], data["layer"], data["agent"], data["content_hash"]
    values, sources, entry_sources = data["values"], data["sources"], data["entry_sources"]
    plugins, findings = data["plugins"], data["findings"]
    if not (isinstance(name, str) and layer in get_args(Layer) and agent in KNOWN_AGENTS):
        return None
    if not (is_content_hash(content_hash) and isinstance(values, dict) and isinstance(sources, dict)):
        return None
    if not (isinstance(entry_sources, dict) and isinstance(plugins, list) and isinstance(findings, list)):
        return None
    return ResolvedLoadout(
        name=name,
        layer=cast(Layer, layer),
        agent=cast(Agent, agent),
        values=MappingProxyType({_text(key): value for key, value in values.items()}),
        sources=MappingProxyType({_text(key): _source(item) for key, item in sources.items()}),
        entry_sources=MappingProxyType(
            {
                _text(key): MappingProxyType({_text(entry): _source(item) for entry, item in _mapping(entries).items()})
                for key, entries in entry_sources.items()
            }
        ),
        plugins=tuple(_plugin(item) for item in plugins),
        findings=tuple(_finding(item) for item in findings),
        content_hash=cast(str, content_hash),
    )


def _plain(value: object) -> object:
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return str(value)


def _source_data(source: Source) -> dict[str, object]:
    return {"kind": source.kind, "file": source.file, "layer": source.layer, "parent": source.parent}


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("expected text")
    return value


def _optional_text(value: object) -> str | None:
    return None if value is None else _text(value)


def _mapping(value: object) -> dict[object, object]:
    if not isinstance(value, dict):
        raise TypeError("expected a mapping")
    return value


def _source(item: object) -> Source:
    data = _mapping(item)
    kind, layer = data["kind"], data["layer"]
    if kind not in get_args(SourceKind) or (layer is not None and layer not in get_args(Layer)):
        raise ValueError("unknown source")
    return Source(
        cast(SourceKind, kind),
        file=_optional_text(data["file"]),
        layer=cast(Layer | None, layer),
        parent=_optional_text(data["parent"]),
    )


def _plugin(item: object) -> PluginEntry:
    data = _mapping(item)
    kind = data["kind"]
    if kind not in ("ref", "path"):
        raise ValueError("unknown plugin kind")
    path = _optional_text(data["path"])
    return PluginEntry(kind, _text(data["value"]), None if path is None else Path(path))


def _finding(item: object) -> Finding:
    data = _mapping(item)
    severity = data["severity"]
    if severity not in ("error", "warning"):
        raise ValueError("unknown severity")
    return Finding(severity, _text(data["message"]), Path(_text(data["file"])))
