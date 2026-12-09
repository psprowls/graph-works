"""Distribution metadata — mirrors code-wiki-okf's and work-tracker-okf's."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

MANIFEST = Path(__file__).resolve().parents[1] / "pyproject.toml"


def manifest() -> dict[str, Any]:
    with MANIFEST.open("rb") as handle:
        return tomllib.load(handle)


def test_version() -> None:
    import doc_wiki_okf

    assert doc_wiki_okf.__version__ == "0.3.3"


def test_dependencies_are_exactly_the_four_the_spec_declares() -> None:
    """Spec §1.1: the tier-3 triple, minus code-graph-io, plus the
    ruamel.yaml `diataxis.retype` imports directly.
    A fifth runtime dependency is a scope decision, not an implementation detail."""
    names = {entry.split(">")[0].split("<")[0].split("=")[0].strip() for entry in manifest()["project"]["dependencies"]}
    assert names == {"okf-io", "okf-ext[schemas]", "ruamel.yaml", "typer"}


def test_the_console_script_names_the_module_that_exists() -> None:
    """Spec §6: the CLI fills the entry `pyproject.toml` reserved for it. An
    entry point naming a module nobody wrote is broken in every environment
    that installs the wheel, so this asserts the module imports."""
    import importlib

    assert manifest()["project"]["scripts"] == {"doc-wiki-okf": "doc_wiki_okf.cli:main"}
    assert importlib.import_module("doc_wiki_okf.cli").main is not None


def test_the_module_root_is_flat_and_singular() -> None:
    """ADR-0006: one module root, no namespace nesting."""
    config = manifest()
    assert config["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["src/doc_wiki_okf"]
    assert config["project"]["name"] == "doc-wiki-okf"


def test_py_typed_ships_inside_the_package() -> None:
    import importlib.resources

    assert (importlib.resources.files("doc_wiki_okf") / "py.typed").is_file()


def test_retired_taxonomy_apis_are_unavailable() -> None:
    import importlib.util

    import doc_wiki_okf.diataxis as diataxis
    import doc_wiki_okf.proposals as proposals

    for name in ("RUBRIC", "TYPE_NAMES", "TypeRubric", "brief"):
        assert not hasattr(diataxis, name)
    for name in ("ADR_DIRECTORY", "ADR_TYPE", "DIATAXIS_LANES", "Lane", "LaneSet", "lane_set"):
        assert not hasattr(proposals, name)
    assert importlib.util.find_spec("doc_wiki_okf.proposals.lanes") is None
    assert importlib.util.find_spec("doc_wiki_okf.diataxis.rubric") is None
