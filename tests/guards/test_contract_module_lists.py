"""Import-linter contract module lists that enumerate members, derived from `packages/*/pyproject.toml`.

Each test finds its contract by `name` and compares the modules it lists with the set the member
manifests imply, so a new member that a contract misses fails here. A contract's `ignore_imports`
are edges, not module-list entries, and are never read as modules.
"""

from __future__ import annotations

import re
import tomllib

from guard_paths import REPO
from test_root_lists import members

BAND_ONE = "The foundation is a strict layer — band-1 packages never import each other"
LANES = "Lanes never import each other"
BELOW_BAND_THREE = "Nothing below band 3 imports the application band"
KERNEL = "gw-kernel imports only what it declares"


def _contract(name: str) -> dict:
    root = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    matching = [c for c in root["tool"]["importlinter"]["contracts"] if c["name"] == name]
    assert len(matching) == 1, f"expected exactly one contract named {name!r}, found {len(matching)}"
    return matching[0]


def _modules(suffix_matches: tuple[str, ...], exact: tuple[str, ...] = ()) -> set[str]:
    return {name.replace("-", "_") for name in members(REPO) if name.endswith(suffix_matches) or name in exact}


def _requirement_name(entry: str) -> str:
    return re.split(r"[\s\[<>=!~;]", entry, maxsplit=1)[0]


def test_band_one_independence_names_every_io_member() -> None:
    assert set(_contract(BAND_ONE)["modules"]) == _modules(("-io",))


def test_lane_independence_names_every_okf_member() -> None:
    contract = _contract(LANES)
    assert contract["type"] == "independence"
    assert set(contract["modules"]) == _modules(("-okf",))


def test_nothing_below_band_three_sources_every_lower_member() -> None:
    assert set(_contract(BELOW_BAND_THREE)["source_modules"]) == _modules(("-io", "-okf"), ("okf-ext",))


def test_kernel_contract_forbids_everything_it_does_not_declare() -> None:
    manifest = members(REPO)["gw-kernel"]
    declared = {_requirement_name(e) for e in manifest["project"].get("dependencies", [])}
    for extra in manifest["project"].get("optional-dependencies", {}).values():
        declared |= {_requirement_name(e) for e in extra}
    root = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    roots = set(root["tool"]["importlinter"]["root_packages"])
    allowed = {"gw_kernel"} | {name.replace("-", "_") for name in declared}
    contract = _contract(KERNEL)
    assert contract["type"] == "forbidden"
    assert contract["source_modules"] == ["gw_kernel"]
    assert set(contract["forbidden_modules"]) == roots - allowed
