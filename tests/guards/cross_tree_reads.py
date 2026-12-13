"""Which repository paths a test reads, and whether its gate unit hashes them.

Scanned: `packages/*/tests` (owned by the package's unit), `scripts/tests` (run
by the `okf-io` unit's root testpaths) and `tests/guards` (the `guards` unit).

This is a SYNTAX-LEVEL analysis of the test source; nothing is imported or run.
It follows `Path(__file__)` anchors (also `pathlib.Path`; `.parent`,
`.parents[N]`, `.resolve()`, `.absolute()`, `.with_name()`), names bound to
them, `/` chains, `Path(root, "a")`, `glob`/`rglob`/`iterdir`,
`:(glob)` git pathspecs, an upward `for x in Path(__file__).parents` search
(`x` is taken to be the repository root; also via a name bound to the file), a
function in the same module whose one `return` is such a path (called, or taken
as a pytest fixture parameter), a parameter named like a path bound elsewhere
in the file or passed one by a same-module call, and `REPO`/`PACKAGES` imported
from `guard_paths`.

What it cannot see, so a read made this way goes unreported. The largest limit:
a read made through product code or a subprocess (`find_violations(root)` from
another module, `uv build`, a default lookup such as
`gw_kernel.hooks._default_scripts_dir`) is invisible; only the test source is
read. The rest:

- helper functions returning the root that are imported, or that compute it
  with anything but one direct `return` of an anchor expression;
- `git rev-parse --show-toplevel` and any other root obtained from a process
  (the `:(glob)` pathspecs passed to git are still seen);
- names imported from other helper modules (`from helpers import REPO`);
- a root passed to a method (`self.walk(root)`), `module.__file__`
  anchors, `os.path`, `joinpath`, and string paths resolved against a `cwd=`;
- a cwd-relative `Path("plugins/gw/SKILL.md").read_text()`;
- a class attribute read as `self.ROOT / ...`;
- `p /= "docs"`, `f"{REPO}/docs/x"`, and tuple assignment;
- `for d in (here.parent, *here.parents)`;
- a fixture that `yield`s the root, or is defined in a `conftest.py`.
"""

from __future__ import annotations

import ast
import posixpath
from collections.abc import Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from package_units import ALIASES

_NAMES_ONLY = (
    "lists sibling package and import-package names only, to check its own src against them; "
    "adding or renaming a workspace member changes uv.lock, a shared input"
)
_UPWARD_PLUGIN = (
    "`_find(relative)`, an upward search with the path as a parameter: every value passed is under "
    "`plugins/`, which the guards unit hashes"
)

#: Test file -> {read pattern: why its unit's hash is enough anyway}. Keyed by the
#: pair, so a new read in an exempted file still fails. False positives and
#: name-only listings only: reading a file outside the unit means the test moves
#: to tests/guards/<package>/.
EXEMPT: dict[str, dict[str, str]] = {
    "packages/config-io/tests/test_boundaries.py": {"packages/*": _NAMES_ONLY},
    "packages/loadouts-io/tests/test_boundaries.py": {"packages/*": _NAMES_ONLY},
    "packages/models-io/tests/test_boundaries.py": {"packages/*": _NAMES_ONLY},
    "packages/plugin-fork-io/tests/test_boundaries.py": {"packages/*": _NAMES_ONLY},
    "packages/repositories-okf/tests/test_repositories_okf_boundaries.py": {"packages/*": _NAMES_ONLY},
    "packages/subagents-io/tests/test_boundaries.py": {"packages/*": _NAMES_ONLY},
    "packages/tokens-io/tests/test_boundaries.py": {"packages/*": _NAMES_ONLY},
    "packages/workflow-orca/tests/test_boundaries.py": {"packages/*": _NAMES_ONLY},
    "packages/gw-cli/tests/test_package_metadata.py": {
        "*": (
            "`_WORKSPACE_ROOT / relative_manifest`, a parameter: only the code-wiki-okf, gw-kernel and gw-cli "
            "manifests are passed, all in gw-cli's dependency closure"
        )
    },
    "packages/gw-serve/tests/test_package.py": {
        "packages/*/pyproject.toml": (
            "`PACKAGES / name` with `name` a parameter: only gw-serve, gw-cli and gw-wire are passed, "
            "all in gw-serve's dependency closure"
        )
    },
    "tests/guards/gw-kernel/test_wait_line_mirrors.py": {"*": _UPWARD_PLUGIN},
    "tests/guards/gw-orchestrate/test_gate_refusals_skill_mirror.py": {"*": _UPWARD_PLUGIN},
    "tests/guards/gw-orchestrate/test_placement_refusals_skill_mirror.py": {"*": _UPWARD_PLUGIN},
    "tests/guards/scripts/test_package_units.py": {
        "*": "`REPO / rel` over the unit table's source, lint and test paths, all under `packages/`"
    },
    "tests/guards/test_package_tests_stay_in_their_unit.py": {
        "*": "`REPO / path` over the EXEMPT keys, all under `packages/` or `tests/guards/`, to check each file exists"
    },
}

_GLOBS = ("glob", "rglob", "iterdir")
_PATHSPEC = ":(glob)"
#: Methods that return the same repository path.
_SAME_PATH = ("resolve", "absolute")


@dataclass(frozen=True)
class _Anchored:
    """A path under the repository, repository-relative; "" is the root."""

    path: str


@dataclass(frozen=True)
class _Literal:
    """A relative path spelled as a literal: usable as a segment, never a read."""

    text: str


_Value = _Anchored | _Literal | None


@dataclass(frozen=True, eq=False)
class _Upward:
    """The loop variable of `for x in <base>.parents`, resolved once every name is indexed."""

    base: ast.expr


_Binding = ast.expr | _Upward | _Anchored | None

#: What `tests/guards/guard_paths.py` exports, for `from guard_paths import ...`.
_GUARD_ANCHORS = {"REPO": _Anchored(""), "PACKAGES": _Anchored("packages")}


@dataclass(eq=False)
class _Scope:
    parent: _Scope | None
    #: name -> assigned values in source order.
    assigns: dict[str, list[_Binding]] = field(default_factory=dict)
    params: dict[str, ast.expr | None] = field(default_factory=dict)
    #: The function this scope belongs to, and its positional parameter names.
    function: str | None = None
    positional: tuple[str, ...] = ()


def _join(base: str, segment: str) -> _Anchored | None:
    path = posixpath.normpath(posixpath.join(base, segment))
    if path == ".." or path.startswith(("../", "/")):
        return None
    return _Anchored("" if path == "." else path)


def _up(path: str, levels: int) -> _Anchored | None:
    parts = path.split("/") if path else []
    if levels > len(parts):
        return None
    return _Anchored("/".join(parts[: len(parts) - levels]))


def _is_path_call(node: ast.AST) -> bool:
    """`Path(...)` or `pathlib.Path(...)`."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "Path"
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "Path"
        and isinstance(func.value, ast.Name)
        and func.value.id == "pathlib"
    )


class _Module:
    def __init__(self, source: str, file: str) -> None:
        self.file = file
        self.tree = ast.parse(source, filename=file)
        self.parents: dict[ast.AST, ast.AST] = {}
        self.scope_of: dict[ast.AST, _Scope] = {}
        self.scopes: list[_Scope] = []
        self.functions: dict[str, tuple[ast.expr, _Scope]] = {}
        #: function name -> every call of it by that bare name, with the calling scope.
        self.calls: dict[str, list[tuple[ast.Call, _Scope]]] = {}
        self.busy: set[ast.expr | _Upward] = set()
        self._index(self.tree, self._new_scope(None))

    def _new_scope(self, parent: _Scope | None) -> _Scope:
        scope = _Scope(parent)
        self.scopes.append(scope)
        return scope

    def _index(self, node: ast.AST, scope: _Scope) -> None:
        self.scope_of[node] = scope
        inner = scope
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            inner = self._new_scope(scope)
            self._index_function(node, inner)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                self._bind(scope, target, node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            self._bind(scope, node.target, node.value)
        elif isinstance(node, ast.For | ast.comprehension):
            upward = isinstance(node.iter, ast.Attribute) and node.iter.attr == "parents"
            self._bind(scope, node.target, _Upward(node.iter.value) if upward else None)
        elif isinstance(node, ast.ImportFrom) and node.module == "guard_paths":
            for alias in node.names:
                if alias.name in _GUARD_ANCHORS:
                    scope.assigns.setdefault(alias.asname or alias.name, []).append(_GUARD_ANCHORS[alias.name])
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            self.calls.setdefault(node.func.id, []).append((node, scope))
        for child in ast.iter_child_nodes(node):
            self.parents[child] = node
            self._index(child, inner)

    def _index_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda, scope: _Scope) -> None:
        args = node.args
        positional = [*args.posonlyargs, *args.args]
        defaults: list[ast.expr | None] = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
        for arg, default in zip([*positional, *args.kwonlyargs], [*defaults, *args.kw_defaults], strict=True):
            scope.params[arg.arg] = default
        if isinstance(node, ast.Lambda):
            return
        scope.function = node.name
        scope.positional = tuple(arg.arg for arg in positional)
        returns = [n for n in ast.walk(node) if isinstance(n, ast.Return) and n.value is not None]
        if len(returns) == 1 and returns[0].value is not None:
            self.functions[node.name] = (returns[0].value, scope)

    @staticmethod
    def _bind(scope: _Scope, target: ast.expr, value: _Binding) -> None:
        if isinstance(target, ast.Name):
            scope.assigns.setdefault(target.id, []).append(value)

    def _value(self, value: _Binding, scope: _Scope) -> _Value:
        if isinstance(value, _Anchored):
            return value
        if value is None or value in self.busy:
            return None
        self.busy.add(value)
        try:
            if isinstance(value, _Upward):
                # Searching up from this file looks for a root-relative path.
                return _Anchored("") if self.resolve(value.base, scope) == _Anchored(self.file) else None
            return self.resolve(value, scope)
        finally:
            self.busy.discard(value)

    def _lookup(self, name: str, scope: _Scope) -> _Value:
        current: _Scope | None = scope
        while current is not None:
            # Last assignment wins; one being resolved (`x = x / "a"`) defers to the one before.
            for value in reversed(current.assigns.get(name, [])):
                if value not in self.busy:
                    return self._value(value, current)
            if name in current.params:
                return self._parameter(name, current)
            current = current.parent
        return None

    def _parameter(self, name: str, scope: _Scope) -> _Value:
        default = self._value(scope.params[name], scope.parent or scope)
        if default is not None:
            return default
        for other in reversed(self.scopes):
            for value in reversed(other.assigns.get(name, [])):
                found = self._value(value, other)
                if isinstance(found, _Anchored):
                    return found
        passed = self._passed(name, scope)
        if passed is not None:
            return passed
        # A pytest fixture: the parameter is the same-module function of that name.
        return self._returned(name)

    def _passed(self, name: str, scope: _Scope) -> _Anchored | None:
        """The first path a same-module call passes for this parameter."""
        for call, caller in self.calls.get(scope.function or "", []):
            argument = next((k.value for k in call.keywords if k.arg == name), None)
            if argument is None and name in scope.positional:
                index = scope.positional.index(name)
                argument = call.args[index] if index < len(call.args) else None
            found = self._value(argument, caller)
            if isinstance(found, _Anchored):
                return found
        return None

    def _returned(self, function: str) -> _Anchored | None:
        if function not in self.functions:
            return None
        returned, inner = self.functions[function]
        value = self._value(returned, inner)
        return value if isinstance(value, _Anchored) else None

    def segment(self, node: ast.expr, scope: _Scope) -> str:
        if isinstance(node, ast.JoinedStr):
            return "*"
        value = self.resolve(node, scope)
        return value.text if isinstance(value, _Literal) else "*"

    def pattern(self, node: ast.expr, scope: _Scope) -> str:
        if isinstance(node, ast.JoinedStr):
            return "".join(str(part.value) if isinstance(part, ast.Constant) else "*" for part in node.values)
        return self.segment(node, scope)

    def resolve(self, node: ast.expr, scope: _Scope) -> _Value:
        if isinstance(node, ast.Constant):
            return _Literal(node.value) if isinstance(node.value, str) else None
        if isinstance(node, ast.Name):
            return self._lookup(node.id, scope)
        if isinstance(node, ast.Call):
            return self._call(node, scope)
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            base = self.resolve(node.value, scope)
            return _up(base.path, 1) if isinstance(base, _Anchored) else None
        if isinstance(node, ast.Subscript):
            return self._parents(node, scope)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left = self.resolve(node.left, scope)
            if isinstance(left, _Anchored):
                return _join(left.path, self.segment(node.right, scope))
            if isinstance(left, _Literal):
                return _Literal(posixpath.join(left.text, self.segment(node.right, scope)))
        return None

    def _parents(self, node: ast.Subscript, scope: _Scope) -> _Value:
        target, index = node.value, node.slice
        if not (isinstance(target, ast.Attribute) and target.attr == "parents"):
            return None
        if not (isinstance(index, ast.Constant) and isinstance(index.value, int) and index.value >= 0):
            return None
        base = self.resolve(target.value, scope)
        return _up(base.path, index.value + 1) if isinstance(base, _Anchored) else None

    def _call(self, node: ast.Call, scope: _Scope) -> _Value:
        func = node.func
        if _is_path_call(node):
            return self._path(node, scope)
        if isinstance(func, ast.Name) and func.id in self.functions:
            return self._returned(func.id)
        if isinstance(func, ast.Attribute) and func.attr in (*_SAME_PATH, "with_name"):
            base = self.resolve(func.value, scope)
            if not isinstance(base, _Anchored):
                return None
            if func.attr in _SAME_PATH:
                return base
            parent = _up(base.path, 1)
            return _join(parent.path, self.segment(node.args[0], scope)) if parent and node.args else None
        return None

    def _path(self, node: ast.Call, scope: _Scope) -> _Value:
        if not node.args:
            return None
        first, *rest = node.args
        is_file = isinstance(first, ast.Name) and first.id == "__file__"
        value = _Anchored(self.file) if is_file else self.resolve(first, scope)
        for arg in rest:
            segment = self.segment(arg, scope)
            if isinstance(value, _Anchored):
                value = _join(value.path, segment)
            elif isinstance(value, _Literal):
                value = _Literal(posixpath.join(value.text, segment))
        return value

    def _is_base(self, node: ast.AST) -> bool:
        """Is `node` (or its `.parent`/`.resolve()`) only the start of a longer read?"""
        while True:
            above = self.parents.get(node)
            derived = isinstance(above, ast.Attribute) and above.attr in ("parent", "parents", *_SAME_PATH)
            applied = isinstance(above, ast.Subscript | ast.Call) and node is _head(above)
            if not (above is not None and (derived or applied)):
                break
            node = above
        if isinstance(above, ast.BinOp) and isinstance(above.op, ast.Div):
            return above.left is node
        return isinstance(above, ast.Attribute) and above.attr in _GLOBS

    def _only_extended(self, node: ast.expr, uses: dict[str, list[ast.Name]]) -> bool:
        """Is `node` bound to a name whose every use starts a longer read?"""
        above = self.parents.get(node)
        if isinstance(above, ast.Assign) and len(above.targets) == 1:
            target = above.targets[0]
        elif isinstance(above, ast.AnnAssign):
            target = above.target
        else:
            return False
        if not isinstance(target, ast.Name):
            return False
        found = uses.get(target.id, [])
        return bool(found) and all(self._is_base(use) for use in found)

    def reads(self) -> Iterator[str]:
        uses: dict[str, list[ast.Name]] = {}
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                uses.setdefault(node.id, []).append(node)
        for node in ast.walk(self.tree):
            scope = self.scope_of.get(node)
            if scope is None:
                continue
            if isinstance(node, ast.Constant):
                if isinstance(node.value, str) and node.value.startswith(_PATHSPEC):
                    yield node.value.removeprefix(_PATHSPEC)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _GLOBS:
                yield from self._glob_read(node, node.func, scope)
            elif _is_chain(node):
                assert isinstance(node, ast.expr)
                value = self.resolve(node, scope)
                if isinstance(value, _Anchored) and not self._is_base(node) and not self._only_extended(node, uses):
                    yield value.path

    def _glob_read(self, node: ast.Call, func: ast.Attribute, scope: _Scope) -> Iterator[str]:
        base = self.resolve(func.value, scope)
        if not isinstance(base, _Anchored):
            return
        if func.attr == "iterdir":
            tail = "*"
        else:
            tail = self.pattern(node.args[0], scope) if node.args else "*"
            if func.attr == "rglob":
                tail = f"**/{tail}"
        found = _join(base.path, tail)
        if found is not None:
            yield found.path


def _head(node: ast.Subscript | ast.Call) -> ast.AST:
    return node.value if isinstance(node, ast.Subscript) else node.func


def _is_chain(node: ast.AST) -> bool:
    if isinstance(node, ast.BinOp):
        return isinstance(node.op, ast.Div)
    if isinstance(node, ast.Call) and _is_path_call(node):
        return len(node.args) > 1
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "with_name"


def reads(source: str, file: str) -> list[str]:
    """Repository-relative read patterns in `source`; `*` stands for a non-literal segment."""
    return sorted({path for path in _Module(source, file).reads() if path})


def covered_globs(manifest: dict[str, Any], unit: str) -> tuple[str, ...]:
    """What `gate_units.unit_hashes` hashes for `unit`: shared inputs plus its dependency closure's."""
    units = {entry["name"]: entry for entry in manifest["units"]}
    seen: set[str] = set()
    todo = [unit]
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(units[name]["depends_on"])
    return (*manifest["shared_inputs"], *(glob for name in sorted(seen) for glob in units[name]["inputs"]))


def is_covered(read: str, globs: tuple[str, ...]) -> bool:
    """A directory counts as covered when its contents are (`packages/x` by `packages/x/**`)."""
    return any(fnmatchcase(read, glob) or fnmatchcase(f"{read}/", glob) for glob in globs)


def _tests(repo: Path) -> Iterator[tuple[Path, str]]:
    """Every scanned test file, with the gate unit that runs it."""
    for path in repo.glob("packages/*/tests/**/*.py"):
        package = path.relative_to(repo).parts[1]
        yield path, ALIASES.get(package, package)
    for path in repo.glob("scripts/tests/**/*.py"):
        yield path, "okf-io"
    for path in repo.glob("tests/guards/**/*.py"):
        yield path, "guards"


def uncovered_reads(repo: Path, manifest: dict[str, Any]) -> dict[str, list[str]]:
    """Test file -> the reads its unit's hash does not cover."""
    found: dict[str, list[str]] = {}
    for path, unit in sorted(_tests(repo)):
        relative = path.relative_to(repo)
        if "fixtures" in relative.parts:
            continue
        globs = covered_globs(manifest, unit)
        file = relative.as_posix()
        missed = [read for read in reads(path.read_text(encoding="utf-8"), file) if not is_covered(read, globs)]
        if missed:
            found[file] = missed
    return found
