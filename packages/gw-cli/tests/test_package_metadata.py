"""Exact dependency intervals; offline resolution is checked in `tests/guards/gw-cli/`."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


def _manifest_requirements(relative_manifest: str) -> dict[str, Requirement]:
    with (_WORKSPACE_ROOT / relative_manifest).open("rb") as handle:
        project = tomllib.load(handle)["project"]
    return {
        canonicalize_name(requirement.name): requirement
        for raw in project["dependencies"]
        for requirement in (Requirement(raw),)
    }


@pytest.mark.parametrize(
    ("manifest", "name", "interval"),
    [
        (
            "packages/code-wiki-okf/pyproject.toml",
            "code-graph-io",
            frozenset({">=0.3.2", "<0.4"}),
        ),
        (
            "packages/gw-kernel/pyproject.toml",
            "code-graph-io",
            frozenset({">=0.3.2", "<0.4"}),
        ),
        (
            "packages/gw-kernel/pyproject.toml",
            "code-wiki-okf",
            frozenset({">=0.5.4", "<0.6"}),
        ),
        (
            "packages/gw-cli/pyproject.toml",
            "code-graph-io",
            frozenset({">=0.3.2", "<0.4"}),
        ),
        (
            "packages/gw-cli/pyproject.toml",
            "code-wiki-okf",
            frozenset({">=0.5.4", "<0.6"}),
        ),
        (
            "packages/gw-cli/pyproject.toml",
            "gw-wire",
            frozenset({">=0.3", "<0.4"}),
        ),
        (
            "packages/gw-cli/pyproject.toml",
            "workflow-orca",
            frozenset({">=0.3", "<0.4"}),
        ),
    ],
)
def test_breaking_code_contract_has_exact_dependency_intervals(
    manifest: str,
    name: str,
    interval: frozenset[str],
) -> None:
    """A stale lower/upper bound must fail even when another version resolves."""
    requirement = _manifest_requirements(manifest)[name]

    assert requirement.marker is None
    assert requirement.url is None
    assert not requirement.extras
    assert frozenset(str(specifier) for specifier in requirement.specifier) == interval
