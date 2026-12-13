"""The package imports, is typed, and declares exactly one runtime dependency."""

from __future__ import annotations

import tomllib
from pathlib import Path

import loadouts_io

PKG_ROOT = Path(__file__).resolve().parents[1]


def test_version_is_static():
    assert loadouts_io.__version__ == "0.1.0"


def test_ships_a_py_typed_marker():
    assert (PKG_ROOT / "src" / "loadouts_io" / "py.typed").is_file()


def test_declares_exactly_one_runtime_dependency():
    # A second runtime dependency is a scope decision, not an implementation
    # detail -- this test is where that decision has to be made deliberately.
    meta = tomllib.loads((PKG_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = meta["project"]["dependencies"]
    assert len(deps) == 1
    assert deps[0].startswith("ruamel.yaml")


def test_all_is_unique_and_bound():
    # Ruff's RUF022 orders constants before classes, so plain `sorted` is not the rule here.
    assert len(set(loadouts_io.__all__)) == len(loadouts_io.__all__)
    for name in loadouts_io.__all__:
        assert hasattr(loadouts_io, name), name
