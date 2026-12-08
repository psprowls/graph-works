"""Helpers the guard tests copied from a test tree they may not import stay identical to their origin.

Both files are read as data and compared as syntax trees with docstrings removed.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from guard_paths import PACKAGES, REPO

GUARDS = REPO / "tests" / "guards"

#: (copy, origin, top-level names to compare; none means the whole module).
COPIES: tuple[tuple[Path, Path, tuple[str, ...]], ...] = (
    (GUARDS / "gw-cli" / "fake_orca_port.py", PACKAGES / "gw-orchestrate" / "tests" / "fake_orca_port.py", ()),
    (
        GUARDS / "gw-cli" / "conformance_fixture.py",
        PACKAGES / "gw-cli" / "tests" / "helpers.py",
        ("_runner", "initialized_workspace"),
    ),
    (
        GUARDS / "gw-cli" / "test_config_cli_reads.py",
        PACKAGES / "gw-cli" / "tests" / "test_config_cli_reads.py",
        ("_workspace",),
    ),
    (
        GUARDS / "workflow-orca" / "test_launch_preferences.py",
        PACKAGES / "workflow-orca" / "tests" / "test_launch_preferences.py",
        ("dispatch", "receipt"),
    ),
    (
        GUARDS / "scripts" / "test_convert_config.py",
        REPO / "scripts" / "tests" / "test_convert_config.py",
        ("HOOK_EXTRACTOR",),
    ),
)


def _name(node: ast.stmt) -> str | None:
    if isinstance(node, ast.FunctionDef | ast.ClassDef):
        return node.name
    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    return None


def _dumps(path: Path, names: tuple[str, ...]) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        documented = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        if isinstance(node, documented) and ast.get_docstring(node) is not None:
            node.body = node.body[1:]
    if not names:
        return [ast.dump(tree)]
    found = {_name(node): ast.dump(node) for node in tree.body}
    assert set(names) <= set(found), f"{path} no longer defines {sorted(set(names) - set(found))}"
    return [found[name] for name in names]


@pytest.mark.parametrize(("copy", "origin", "names"), COPIES, ids=[f"{c.parent.name}/{c.name}" for c, _, _ in COPIES])
def test_a_copied_helper_matches_its_origin(copy: Path, origin: Path, names: tuple[str, ...]) -> None:
    assert _dumps(copy, names) == _dumps(origin, names), f"{copy} drifted from {origin}"
