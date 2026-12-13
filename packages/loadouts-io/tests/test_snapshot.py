from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from types import MappingProxyType

import pytest
from loadout_files import loadout
from loadouts_io import (
    Finding,
    Overrides,
    PluginEntry,
    ResolvedLoadout,
    Source,
    is_content_hash,
    resolve_loadout,
    restore_snapshot,
    snapshot_data,
)


def _by_hand() -> ResolvedLoadout:
    """Every shape `Source` and `entry_sources` can express, built without the resolver."""
    file_source = Source("file", file="a.md", layer="shared")
    return ResolvedLoadout(
        name="a",
        layer="local",
        agent="codex",
        values={
            "agent": "codex",
            "model": "m",
            "plugins": ["x@m", "./p"],
            "env": {"TOKEN": "s3cret", "N": "1"},
            "settings": {"nested": [1, 2.5, True, None, {"k": "v"}]},
        },
        sources={
            "agent": file_source,
            "model": Source("override"),
            "plugins": Source("parent", file="b.md", layer="local", parent="b"),
            "env": Source("parent", file="c.md", layer="shared", parent="c"),
        },
        entry_sources={
            "plugins": {"x@m": file_source, "./p": Source("parent", "b.md", "local", "b")},
            "env": {"TOKEN": Source("override"), "N": file_source},
        },
        plugins=(PluginEntry("ref", "x@m"), PluginEntry("path", "./p", Path("/w/loadouts/p"))),
        findings=(Finding("warning", "careful", Path("/w/loadouts/a.md")), Finding("error", "bad", Path("b.md"))),
        content_hash="ab" * 32,
    )


def test_a_resolved_loadout_built_by_hand_survives_a_json_round_trip() -> None:
    original = _by_hand()

    restored = restore_snapshot(json.loads(json.dumps(snapshot_data(original))))

    assert restored == original


def test_a_resolved_loadout_from_the_resolver_survives_a_json_round_trip(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "model: opus", "plugins:", "  - x@m", "env:", "  K: v")
    resolved = resolve_loadout(tmp_path, "a", Overrides(effort="high")).resolved
    assert resolved is not None

    assert restore_snapshot(json.loads(json.dumps(snapshot_data(resolved)))) == resolved


def test_the_plain_data_covers_every_field_of_a_resolved_loadout() -> None:
    names = {item.name for item in dataclasses.fields(ResolvedLoadout)}

    assert set(snapshot_data(_by_hand())) == names | {"version"}


def test_every_field_is_restored_not_defaulted() -> None:
    original = _by_hand()
    restored = restore_snapshot(snapshot_data(original))
    assert restored is not None

    for item in dataclasses.fields(ResolvedLoadout):
        assert getattr(restored, item.name) == getattr(original, item.name), item.name
        assert getattr(restored, item.name), item.name


def test_restored_mappings_are_read_only() -> None:
    restored = restore_snapshot(snapshot_data(_by_hand()))
    assert restored is not None

    assert isinstance(restored.values, MappingProxyType)
    assert isinstance(restored.sources, MappingProxyType)
    assert isinstance(restored.entry_sources["env"], MappingProxyType)


def test_a_value_that_is_not_json_is_stored_as_its_text() -> None:
    import datetime

    original = dataclasses.replace(_by_hand(), values={"when": datetime.date(2026, 1, 2)})

    assert snapshot_data(original)["values"] == {"when": "2026-01-02"}


def _mutate(path: list[str | int], value: object) -> dict[str, object]:
    data = copy.deepcopy(snapshot_data(_by_hand()))
    target: object = data
    for step in path[:-1]:
        target = target[step]  # type: ignore[index]
    target[path[-1]] = value  # type: ignore[index]
    return data


@pytest.mark.parametrize(
    "data",
    [
        None,
        "text",
        [],
        {},
        {"version": 1},
        _mutate(["version"], 2),
        _mutate(["name"], 3),
        _mutate(["layer"], "team"),
        _mutate(["agent"], "gpt"),
        _mutate(["agent"], None),
        _mutate(["content_hash"], "short"),
        _mutate(["content_hash"], "AB" * 32),
        _mutate(["values"], []),
        _mutate(["sources"], "x"),
        _mutate(["entry_sources"], []),
        _mutate(["plugins"], {}),
        _mutate(["findings"], {}),
        _mutate(["sources", "agent", "kind"], "elsewhere"),
        _mutate(["sources", "agent", "layer"], "team"),
        _mutate(["sources", "agent", "file"], 3),
        _mutate(["sources", "agent"], "file"),
        _mutate(["entry_sources", "env"], 3),
        _mutate(["entry_sources", "env", "N", "kind"], None),
        _mutate(["plugins", 0, "kind"], "dir"),
        _mutate(["plugins", 0, "value"], 3),
        _mutate(["plugins", 1, "path"], 3),
        _mutate(["plugins", 0], "x@m"),
        _mutate(["findings", 0, "severity"], "note"),
        _mutate(["findings", 0, "file"], None),
        _mutate(["findings", 0, "message"], 3),
    ],
)
def test_data_that_is_not_a_snapshot_is_not_usable_and_does_not_raise(data: object) -> None:
    assert restore_snapshot(data) is None


@pytest.mark.parametrize("missing", ["name", "layer", "agent", "values", "sources", "entry_sources", "plugins"])
def test_a_snapshot_missing_a_field_is_not_usable(missing: str) -> None:
    data = snapshot_data(_by_hand())
    del data[missing]

    assert restore_snapshot(data) is None


def test_a_content_hash_is_64_lowercase_hex_digits() -> None:
    assert is_content_hash("0" * 64)
    assert not is_content_hash("0" * 63)
    assert not is_content_hash("0" * 65)
    assert not is_content_hash("A" * 64)
    assert not is_content_hash("../" + "0" * 61)
    assert not is_content_hash(None)
