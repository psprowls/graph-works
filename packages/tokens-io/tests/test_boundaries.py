"""The band-1 contract, held mechanically by walking this package's own AST.

The root `[tool.importlinter]` carries the workspace half of this rule: an
`independence` contract over the band-1 packages. It is not a substitute for
this walk -- its `modules` list is enumerated, while the sibling set below is
derived from the filesystem, so a package added later is covered here with no
edit. The contract catches the converse: an edge introduced from the other
side, in a package this file never opens.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "tokens_io"
PACKAGES_DIR = Path(__file__).resolve().parents[3] / "packages"

#: Everything this package may import: the standard library and its one
#: declared third-party dependency.
THIRD_PARTY = frozenset({"tiktoken"})


def modules() -> list[Path]:
    found = sorted(SRC.rglob("*.py"))
    assert found, f"no modules found under {SRC} -- the walk is looking in the wrong place"
    return found


def import_roots(path: Path) -> set[str]:
    """The first segment of every module this file imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def sibling_import_names() -> set[str]:
    """Every workspace package's import name, derived from the filesystem.

    Derived rather than hardcoded so a package added later is covered without
    an edit here.
    """
    names = {
        src_dir.name
        for pkg in PACKAGES_DIR.iterdir()
        if (pkg / "src").is_dir()
        for src_dir in (pkg / "src").iterdir()
        if src_dir.is_dir()
    }
    assert "tokens_io" in names, "the sibling walk did not find tokens_io -- check PACKAGES_DIR"
    return names - {"tokens_io"}


def test_the_sibling_walk_sees_more_than_one_package():
    # Guards the guard: an empty sibling set would make the next test vacuous.
    assert len(sibling_import_names()) >= 2


@pytest.mark.parametrize("module", modules(), ids=lambda p: p.name)
def test_no_module_imports_another_workspace_package(module):
    assert not (import_roots(module) & sibling_import_names())


@pytest.mark.parametrize("module", modules(), ids=lambda p: p.name)
def test_imports_only_the_stdlib_and_tiktoken(module):
    import sys

    outside = import_roots(module) - set(sys.stdlib_module_names) - THIRD_PARTY - {"__future__"}
    assert outside == set()
