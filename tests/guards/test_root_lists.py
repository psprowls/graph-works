"""Every root list that enumerates workspace members, derived from `packages/*/pyproject.toml`.

A new member has to be named by hand in the root `pyproject.toml` (`[tool.uv.sources]`, the root
dev group, import-linter's `root_packages`), in `scripts/package_units.py` `UNITS`, and in the
justfile's `_test-*` / `_cov-*` recipes and their `pkgs=(...)` arrays. Each test here compares one
of those lists with the member set read from the filesystem, so a member that one list misses fails
here rather than silently going unchecked. `test_a_planted_member_is_missed_by_every_list` proves
each comparison actually notices a miss.

`members()` is the shared reader; other guard tests import it.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest
from guard_paths import REPO

#: The recipe-name stem for a unit whose recipes are not named after it.
RECIPE_STEMS: dict[str, str] = {"okf-io": "okf"}
#: The one ruff per-file-ignores key every member's tests ride on.
TEST_IGNORE_GLOB = "packages/*/tests/**"


def members(repo: Path) -> dict[str, dict]:
    """Distribution name -> parsed `pyproject.toml`, for every `packages/*/pyproject.toml` under *repo*."""
    found: dict[str, dict] = {}
    for path in sorted((repo / "packages").glob("*/pyproject.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        found[data["project"]["name"]] = data
    return found


@dataclass(frozen=True)
class Diff:
    """What a list misses (`missing`) and what it names that is not a member (`extra`)."""

    missing: frozenset[str]
    extra: frozenset[str]

    def message(self, what: str) -> str:
        return f"{what}: missing {sorted(self.missing)}, extra {sorted(self.extra)}"


def _diff(expected: set[str], actual: set[str]) -> Diff:
    return Diff(frozenset(expected - actual), frozenset(actual - expected))


def _root(repo: Path) -> dict:
    return tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))


def _requirement_name(entry: str) -> str:
    return re.split(r"[\s\[<>=!~;]", entry, maxsplit=1)[0]


def _package_units(repo: Path) -> ModuleType:
    """Load *repo*'s `scripts/package_units.py` under a name private to that path."""
    path = repo / "scripts" / "package_units.py"
    name = f"_root_lists_package_units_{abs(hash(str(path)))}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


def uv_sources_diff(repo: Path) -> Diff:
    sources = _root(repo)["tool"]["uv"]["sources"]
    workspace = {name for name, source in sources.items() if source.get("workspace")}
    return _diff(set(members(repo)), workspace)


def root_dev_group_diff(repo: Path) -> Diff:
    names = {_requirement_name(e) for e in _root(repo)["dependency-groups"]["dev"] if isinstance(e, str)}
    expected = set(members(repo))
    # Third-party dev tools are not members; only a member-shaped name that is not one is "extra".
    sources = set(_root(repo)["tool"]["uv"]["sources"])
    return _diff(expected, names & (expected | sources))


def importlinter_root_packages_diff(repo: Path) -> Diff:
    roots = set(_root(repo)["tool"]["importlinter"]["root_packages"])
    return _diff({name.replace("-", "_") for name in members(repo)}, roots)


def package_units_diff(repo: Path) -> Diff:
    units = _package_units(repo)
    covered = {unit.name for unit in units.UNITS} | set(units.ALIASES)
    return _diff(set(members(repo)), covered)


def justfile_recipes_diff(repo: Path) -> Diff:
    """Every unit's `_test-` and `_cov-` recipe, each defined and listed in its `pkgs=(...)` array.

    The expected units are derived from the members through `ALIASES`, not read from `UNITS`, so
    a member that `UNITS` also misses is still reported here.
    """
    aliases = _package_units(repo).ALIASES
    text = (repo / "justfile").read_text(encoding="utf-8")
    defined = set(re.findall(r"^(_(?:test|cov)-[\w-]+):", text, flags=re.MULTILINE))
    arrays = re.findall(r"^\s*pkgs=\(([^)]*)\)", text, flags=re.MULTILINE)
    listed = {name for array in arrays for name in array.split()}
    units = {aliases.get(name, name) for name in members(repo)}
    expected = {f"_{kind}-{RECIPE_STEMS.get(unit, unit)}" for unit in units for kind in ("test", "cov")}
    return _diff(expected, defined & listed)


COMPARISONS: dict[str, Callable[[Path], Diff]] = {
    "[tool.uv.sources]": uv_sources_diff,
    "root dev group": root_dev_group_diff,
    "import-linter root_packages": importlinter_root_packages_diff,
    "package_units UNITS": package_units_diff,
    "justfile _test-/_cov- recipes": justfile_recipes_diff,
}


def _assert_matches(what: str) -> None:
    diff = COMPARISONS[what](REPO)
    assert not diff.missing and not diff.extra, diff.message(what)


def test_members_reads_every_package_manifest() -> None:
    found = members(REPO)
    assert set(found) == {p.parent.name for p in (REPO / "packages").glob("*/pyproject.toml")}
    assert all("project" in data for data in found.values())


def test_uv_sources_name_every_member() -> None:
    _assert_matches("[tool.uv.sources]")


def test_root_dev_group_names_every_member() -> None:
    _assert_matches("root dev group")


def test_importlinter_root_packages_name_every_member() -> None:
    _assert_matches("import-linter root_packages")


def test_package_units_name_every_member() -> None:
    _assert_matches("package_units UNITS")


def test_justfile_test_and_cov_recipes_cover_every_unit() -> None:
    _assert_matches("justfile _test-/_cov- recipes")


def test_ruff_test_ignore_is_a_glob() -> None:
    ignores = _root(REPO)["tool"]["ruff"]["lint"]["per-file-ignores"]
    assert TEST_IGNORE_GLOB in ignores
    per_package = sorted(key for key in ignores if re.fullmatch(r"packages/[^/*]+/tests/\*\*", key))
    assert per_package == [], f"per-package test ignores left beside {TEST_IGNORE_GLOB!r}: {per_package}"


@pytest.mark.parametrize("what", sorted(COMPARISONS))
def test_a_planted_member_is_missed_by_every_list(tmp_path: Path, what: str) -> None:
    shutil.copyfile(REPO / "pyproject.toml", tmp_path / "pyproject.toml")
    shutil.copyfile(REPO / "justfile", tmp_path / "justfile")
    (tmp_path / "scripts").mkdir()
    shutil.copyfile(REPO / "scripts" / "package_units.py", tmp_path / "scripts" / "package_units.py")
    for manifest in (REPO / "packages").glob("*/pyproject.toml"):
        target = tmp_path / "packages" / manifest.parent.name
        target.mkdir(parents=True)
        shutil.copyfile(manifest, target / "pyproject.toml")
    planted = tmp_path / "packages" / "zz-io"
    planted.mkdir()
    manifest = '[project]\nname = "zz-io"\nversion = "0.1.0"\n'
    (planted / "pyproject.toml").write_text(manifest, encoding="utf-8", newline="\n")

    diff = COMPARISONS[what](tmp_path)

    if what == "justfile _test-/_cov- recipes":
        assert diff.missing == {"_test-zz-io", "_cov-zz-io"}, diff.message(what)
    elif what == "import-linter root_packages":
        assert diff.missing == {"zz_io"}, diff.message(what)
    else:
        assert diff.missing == {"zz-io"}, diff.message(what)
