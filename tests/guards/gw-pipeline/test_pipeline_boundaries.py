"""Cross-package halves of gw-pipeline's boundary; the own-package rules stay in its suite."""

from __future__ import annotations

import ast

import pytest
from guard_paths import PACKAGES
from gw_kernel.testing.boundaries import module_name, scan_imports, under

#: gw-pipeline's test-only modules, which no shipped source may import.
SUPPORT = ("gw_pipeline.testing", "gw_pipeline.test_support")
#: The one engine call in the workspace: file, enclosing function, `commit=` source.
ENGINE_CALL = ("gw-pipeline/src/gw_pipeline/mutate.py", "_engine", "proposal.commit")


def test_production_packages_do_not_import_migrated_test_support():
    found = []
    for root in sorted(PACKAGES.glob("*/src")):
        for path in sorted(root.rglob("*.py")):
            module = module_name(path, root)
            if module == "gw_pipeline.testing" or module.startswith("gw_pipeline.test_support."):
                continue
            scan = scan_imports(path.read_text(encoding="utf-8"), module=module)
            found.extend(
                f"{path}:{target}"
                for target in scan.targets + scan.projections
                if any(under(target, support) for support in SUPPORT)
            )
    assert found == []


def engine_calls(sources: dict[str, str]) -> list[tuple[str, str, str | None]]:
    """Every call in *sources* of something named exactly `apply_mutation`."""
    found: list[tuple[str, str, str | None]] = []

    def visit(path: str, node: ast.AST, scope: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = node.name
        if isinstance(node, ast.Call) and "apply_mutation" in (
            getattr(node.func, "id", None),
            getattr(node.func, "attr", None),
        ):
            commit = next((ast.unparse(k.value) for k in node.keywords if k.arg == "commit"), None)
            found.append((path, scope, commit))
        for child in ast.iter_child_nodes(node):
            visit(path, child, scope)

    for path, source in sources.items():
        visit(path, ast.parse(source), "<module>")
    return found


def test_only_the_owner_calls_apply_mutation():
    found = engine_calls(
        {
            path.relative_to(PACKAGES).as_posix(): path.read_text(encoding="utf-8")
            for path in PACKAGES.glob("*/src/**/*.py")
        }
    )
    assert found == [ENGINE_CALL], f"apply_mutation must be called once, by the mutation owner: {found}"


@pytest.mark.parametrize(
    "path,source,expected",
    [
        ("gw-work/src/gw_work/injected.py", "def added():\n    apply_mutation(layout, plan)\n", ("added", None)),
        (
            "gw-work/src/gw_work/injected.py",
            "def added():\n    transactions.apply_mutation(layout, plan, commit=proposal.commit)\n",
            ("added", "proposal.commit"),
        ),
        (ENGINE_CALL[0], "def _engine():\n    apply_mutation(layout, plan, commit=None)\n", ("_engine", "None")),
        (
            "gw-pipeline/src/gw_pipeline/transactions.py",
            "def recover():\n    apply_mutation(layout, plan, commit=None)\n",
            ("recover", "None"),
        ),
    ],
)
def test_a_stray_apply_mutation_call_is_reported(path, source, expected):
    found = engine_calls({path: source, "gw-work/src/gw_work/other.py": "_apply_mutation(plan)\n"})
    assert found == [(path, *expected)]
    assert found != [ENGINE_CALL]
