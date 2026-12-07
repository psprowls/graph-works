"""The config catalog and the manifest reader agree on per-repository keys.

The reader (`code_wiki_okf.config`) keeps its own allow-list and may not import
the catalog, so a key declared in one and not the other breaks every workspace
config load. This is the guard.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from code_wiki_okf.config import config_from_mapping
from config_io import ConfigEntry
from gw_kernel.workspace.manifest import CATALOG

_PREFIX = "repositories.*."
_SAMPLES: dict[str, object] = {"str": "x", "list[str]": ["x"]}
_REPOSITORY_ENTRIES = tuple(entry for entry in CATALOG if entry.key.startswith(_PREFIX))


@pytest.mark.parametrize("entry", _REPOSITORY_ENTRIES, ids=lambda entry: entry.key)
def test_the_manifest_reader_accepts_every_catalog_repository_key(entry: ConfigEntry, tmp_path: Path) -> None:
    repository: dict[str, Any] = {"path": "."}
    *parents, leaf = entry.key.removeprefix(_PREFIX).split(".")
    block = repository
    for parent in parents:
        block = block.setdefault(parent, {})
    block[leaf] = entry.allowed[0] if entry.allowed else _SAMPLES[entry.type]

    config = config_from_mapping(
        {"repositories": {"code": repository}},
        anchor=tmp_path,
        bundle_root=tmp_path / "okf",
        graph_dir=tmp_path / "g",
        declarations_dir=tmp_path / ".gw",
        source="workspace.yaml",
    )

    assert [repo.name for repo in config.repos] == ["code"]
