#!/usr/bin/env python3
"""Fail when a workspace member's imports disagree with its declared dependencies.

Wired into `just check` as `deps`, beside `contracts`, and run once over the
whole workspace (D-006, D-009 in work item
tech-debt-graph-works-package-boundaries). deptry cannot do this job: it reads
one `pyproject.toml` per run and cannot check `src/` against runtime
dependencies and `tests/` against runtime plus dev groups in one pass.

For every member under `packages/*`:

- `src/` imports must resolve to the member itself, the stdlib, or a
  distribution named in `[project] dependencies` or any optional-dependency
  group. An import lexically inside an `if TYPE_CHECKING:` block also resolves
  against the member's own `[dependency-groups]` (never the root dev group);
  function-body or lazy imports do not. A workspace member counts only when named directly: reaching one
  through another member's requirements is `undeclared`.
- `tests/` imports may additionally use the member's own `[dependency-groups]`,
  any module or package found under its `tests/` (or the repo-root
  `conftest.py`), and third-party tooling in the root dev group (D-008) --
  but never a workspace member the root dev group names.
- A runtime or optional dependency no `src/` module imports is `unused`,
  unless `EXEMPT` names it. Dev groups are not checked for unused entries.
- A dev-group entry naming a member that runtime-depends on this one, or that
  sits in a higher layer of the five-slice contract, is an `upward-test-edge`.
- `pytest` may be imported from `src/` only under a `testing` module or
  package (`pytest-in-runtime`), and only `testing` modules may import another
  `*.testing` module (`testing-import`).
- A `src/` import of another member's `_`-prefixed module is `private-module`
  (D-010: modules only; private *names* are a separate item).
- An `EXEMPT` entry whose distribution is now imported, or is no longer
  declared, is a `stale-exemption`.

Imports are every `Import` and absolute `ImportFrom` node at any depth
(`TYPE_CHECKING` blocks and function bodies included). Files under a
`fixtures` directory are test data, not code, and are skipped. `tests/guards/`
and `scripts/` are not scanned: guards run with every package installed.

Run from the repository root:  check_declared_imports.py [ROOT]
"""

from __future__ import annotations

import argparse
import ast
import importlib.metadata
import re
import sys
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parent))

from affected_packages import _req_name  # noqa: E402
from package_units import force_lf_stdout  # noqa: E402

SLICE_CONTRACT = "The application band is a tree of five slices beneath the interfaces"

# (member, distribution) -> why a declared runtime dependency no src/ module
# imports is still needed (a pytest plugin, a stub-only extra, ...).
EXEMPT: dict[tuple[str, str], str] = {}

Scope = Literal["src", "tests"]


@dataclass(frozen=True)
class Finding:
    member: str
    scope: Scope
    code: str
    detail: str
    path: str


@dataclass
class _Member:
    name: str
    root: Path
    modules: set[str]
    runtime: set[str]
    dev: set[str]
    pyproject: str
    imported: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _Import:
    module: str
    names: tuple[str, ...]
    line: int
    type_only: bool = False


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirements(entries: object) -> set[str]:
    names: set[str] = set()
    if isinstance(entries, list):
        for entry in entries:
            name = _req_name(entry) if isinstance(entry, str) else None
            if name is not None:
                names.add(_norm(name))
    return names


def _load(path: Path) -> dict[str, object]:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _members(root: Path) -> dict[str, _Member]:
    members: dict[str, _Member] = {}
    for pyproject in sorted((root / "packages").glob("*/pyproject.toml")):
        data = _load(pyproject)
        project = data.get("project", {})
        assert isinstance(project, dict)
        runtime = _requirements(project.get("dependencies", []))
        for group in (project.get("optional-dependencies") or {}).values():
            runtime |= _requirements(group)
        dev: set[str] = set()
        for group in (data.get("dependency-groups") or {}).values():  # type: ignore[union-attr]
            dev |= _requirements(group)
        src = pyproject.parent / "src"
        modules = {
            p.stem if p.suffix == ".py" else p.name
            for p in (src.iterdir() if src.is_dir() else ())
            if (p.is_dir() and not p.name.endswith(".egg-info") and p.name != "__pycache__") or p.suffix == ".py"
        }
        name = _norm(str(project["name"]))
        members[name] = _Member(
            name=name,
            root=pyproject.parent,
            modules=modules,
            runtime=runtime - {name},
            dev=dev,
            pyproject=pyproject.relative_to(root).as_posix(),
        )
    return members


def _imports(path: Path) -> Iterator[_Import]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        return
    type_only = _type_checking_nodes(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield _Import(alias.name, (), node.lineno, id(node) in type_only)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield _Import(node.module, tuple(a.name for a in node.names), node.lineno, id(node) in type_only)


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING" and isinstance(test.value, ast.Name) and test.value.id in {"typing", "t"}


def _type_checking_nodes(tree: ast.AST) -> set[int]:
    """`id()` of every node lexically inside an `if TYPE_CHECKING:` body, not a function body within one."""
    inside: set[int] = set()

    def visit(node: ast.AST, flagged: bool) -> None:
        if flagged:
            inside.add(id(node))
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                visit(child, False)
            elif isinstance(node, ast.If) and _is_type_checking(node.test):
                visit(child, flagged or child in node.body)
            else:
                visit(child, flagged)

    visit(tree, False)
    return inside


def _python_files(base: Path) -> list[Path]:
    if not base.is_dir():
        return []
    return sorted(p for p in base.rglob("*.py") if "fixtures" not in p.relative_to(base).parts[:-1])


def _module_path(src: Path, path: Path) -> tuple[str, ...]:
    parts = path.relative_to(src).with_suffix("").parts
    return parts[:-1] if parts[-1] == "__init__" else parts


def _test_local_modules(tests: Path) -> set[str]:
    local: set[str] = set()
    for path in _python_files(tests):
        rel = path.relative_to(tests)
        local.add(path.stem)
        local.update(rel.parts[:-1])
    return local


def _testing_module(imp: _Import) -> str | None:
    """The `<anything>.testing[.*]` module this import reaches, if any."""
    if "testing" in imp.module.split(".")[1:]:
        return imp.module
    if "testing" in imp.names:
        return f"{imp.module}.testing"
    return None


def _private_module(target: _Member, imp: _Import) -> str | None:
    """The dotted path of a `_`-prefixed module of `target` this import reaches, if any."""
    src = target.root / "src"
    candidates = [imp.module] + [f"{imp.module}.{name}" for name in imp.names if name != "*"]
    for dotted in candidates:
        parts = dotted.split(".")
        if not any(p.startswith("_") and not (p.startswith("__") and p.endswith("__")) for p in parts[1:]):
            continue
        base = src.joinpath(*parts)
        if base.is_dir() or base.with_suffix(".py").is_file():
            return dotted
    return None


def _runtime_closure(members: Mapping[str, _Member], start: str) -> set[str]:
    seen: set[str] = set()
    frontier = [start]
    while frontier:
        for dep in members[frontier.pop()].runtime:
            if dep in members and dep not in seen:
                seen.add(dep)
                frontier.append(dep)
    return seen


def _layer_ranks(root: Path, members: Mapping[str, _Member]) -> dict[str, int]:
    tool = _load(root / "pyproject.toml").get("tool", {})
    contracts = tool.get("importlinter", {}).get("contracts", []) if isinstance(tool, dict) else []
    by_module = {module: m.name for m in members.values() for module in m.modules}
    for contract in contracts:
        if contract.get("name") != SLICE_CONTRACT:
            continue
        ranks: dict[str, int] = {}
        for rank, layer in enumerate(contract.get("layers", [])):
            for module in re.split(r"[|:]", layer):
                member = by_module.get(module.strip())
                if member is not None:
                    ranks[member] = rank
        return ranks
    return {}


def check(root: Path, distributions: Mapping[str, Sequence[str]]) -> list[Finding]:
    root = root.resolve()
    members = _members(root)
    by_module = {module: m.name for m in members.values() for module in m.modules}
    root_data = _load(root / "pyproject.toml")
    root_dev: set[str] = set()
    for group in (root_data.get("dependency-groups") or {}).values():  # type: ignore[union-attr]
        root_dev |= _requirements(group)
    root_dev -= set(members)
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    root_conftest = {"conftest"} if (root / "conftest.py").is_file() else set()
    findings: set[Finding] = set()

    def dists_of(top: str, allowed: set[str]) -> set[str]:
        if top in by_module:
            return {by_module[top]}
        installed = {_norm(d) for d in distributions.get(top, ())}
        # An extra `just sync` does not install has no entry: trust a declared
        # requirement spelled like the import name.
        return installed or ({_norm(top)} & allowed)

    for member in members.values():
        src = member.root / "src"
        for path in _python_files(src):
            rel = f"{path.relative_to(root).as_posix()}"
            in_testing = "testing" in _module_path(src, path)
            for imp in _imports(path):
                where = f"{rel}:{imp.line}"
                top = imp.module.split(".")[0]
                if top in stdlib or top in member.modules:
                    owners: set[str] = set()
                else:
                    owners = dists_of(top, member.runtime | member.dev if imp.type_only else member.runtime)
                    member.imported |= owners
                    resolvable = member.runtime | member.dev if imp.type_only else member.runtime
                    if not owners & resolvable:
                        findings.add(Finding(member.name, "src", "undeclared", _describe(top, owners), where))
                if top == "pytest" and not in_testing:
                    detail = "imports pytest outside a testing module or package"
                    findings.add(Finding(member.name, "src", "pytest-in-runtime", detail, where))
                if not in_testing:
                    reached = _testing_module(imp)
                    if reached is not None:
                        detail = f"imports {reached} outside a testing module or package"
                        findings.add(Finding(member.name, "src", "testing-import", detail, where))
                target = by_module.get(top)
                if target is not None and target != member.name:
                    private = _private_module(members[target], imp)
                    if private is not None:
                        detail = f"imports {private}, a private module of {target}"
                        findings.add(Finding(member.name, "src", "private-module", detail, where))

        tests = member.root / "tests"
        allowed = member.runtime | member.dev | root_dev | {member.name}
        local = _test_local_modules(tests) | root_conftest
        for path in _python_files(tests):
            rel = path.relative_to(root).as_posix()
            for imp in _imports(path):
                top = imp.module.split(".")[0]
                if top in stdlib or top in member.modules or top in local:
                    continue
                owners = dists_of(top, allowed)
                if not owners & allowed:
                    detail = _describe(top, owners)
                    findings.add(Finding(member.name, "tests", "undeclared", detail, f"{rel}:{imp.line}"))

    exempt = {(_norm(m), _norm(d)): reason for (m, d), reason in EXEMPT.items()}
    for member in members.values():
        for dist in sorted(member.runtime - member.imported):
            if (member.name, dist) not in exempt:
                detail = f"declares {dist} but no src/ module imports it"
                findings.add(Finding(member.name, "src", "unused", detail, member.pyproject))

    for name, dist in sorted(exempt):
        owner = members.get(name)
        where = owner.pyproject if owner else "scripts/check_declared_imports.py"
        if owner is None or dist not in owner.runtime:
            detail = f"EXEMPT names {dist}, which {name} declares nowhere"
            findings.add(Finding(name, "src", "stale-exemption", detail, where))
        elif dist in owner.imported:
            detail = f"EXEMPT names {dist}, which a src/ module now imports"
            findings.add(Finding(name, "src", "stale-exemption", detail, where))

    ranks = _layer_ranks(root, members)
    for member in members.values():
        for target in sorted(member.dev & set(members) - {member.name}):
            if member.name in _runtime_closure(members, target):
                detail = f"dev group names {target}, which runtime-depends on {member.name}"
            elif member.name in ranks and target in ranks and ranks[target] < ranks[member.name]:
                detail = f"dev group names {target}, a higher layer of the application-slice contract"
            else:
                continue
            findings.add(Finding(member.name, "tests", "upward-test-edge", detail, member.pyproject))

    return sorted(findings, key=lambda f: (f.member, f.scope, f.code, f.path, f.detail))


def _describe(top: str, owners: set[str]) -> str:
    if not owners:
        return f"imports {top} (no installed distribution)"
    return f"imports {top} (distribution {', '.join(sorted(owners))})"


def main(argv: list[str] | None = None) -> int:
    force_lf_stdout()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "", allow_abbrev=False)
    parser.add_argument("root", type=Path, nargs="?", default=Path("."), help="repo root to scan (default: cwd)")
    args = parser.parse_args(argv)
    findings = check(args.root, importlib.metadata.packages_distributions())
    for f in findings:
        print(f"{f.member} {f.scope} {f.code}: {f.detail} ({f.path})")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
