"""The package imports, is typed, and declares exactly one runtime dependency."""

from __future__ import annotations

import tomllib
from pathlib import Path

import tokens_io

PKG_ROOT = Path(__file__).resolve().parents[1]


def test_version_is_static():
    assert tokens_io.__version__ == "0.1.0"


def test_ships_a_py_typed_marker():
    assert (PKG_ROOT / "src" / "tokens_io" / "py.typed").is_file()


def test_declares_exactly_one_runtime_dependency():
    # A second runtime dependency is a scope decision, not an implementation
    # detail -- this test is where that decision has to be made deliberately.
    meta = tomllib.loads((PKG_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = meta["project"]["dependencies"]
    assert len(deps) == 1
    assert deps[0].startswith("tiktoken")


def test_all_is_sorted_and_bound():
    assert tokens_io.__all__ == sorted(tokens_io.__all__)
    for name in tokens_io.__all__:
        assert hasattr(tokens_io, name), name


def test_the_public_surface_is_count_tokens():
    assert tokens_io.__all__ == ["count_tokens"]
