"""One rule for every internal version range, against the depended-on member's current version (D-005).

The range is `>=X.Y.0,<X.(Y+1)`: pre-1.0 a minor bump is breaking (ADR-0007), so it admits the current minor
and nothing newer. It covers every member's runtime, optional and dev-group entries that name a member,
extras and self-references included. The root `pyproject.toml` is not a member and is exempt.
"""

from __future__ import annotations

import re

import pytest
from guard_paths import REPO
from test_root_lists import members

_REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*([^;]*?)\s*(?:;.*)?$")


def expected_range(version: str) -> str:
    major, minor, *_ = version.split(".")
    return f">={major}.{minor}.0,<{major}.{int(minor) + 1}"


def parse_requirement(entry: str) -> tuple[str, str]:
    """`"okf-ext[schemas]>=0.5.0,<0.6"` -> `("okf-ext", ">=0.5.0,<0.6")`, whitespace stripped."""
    match = _REQUIREMENT.match(entry)
    assert match is not None, entry
    return match.group(1), re.sub(r"\s+", "", match.group(2))


def _entries(pyproject: dict) -> list[str]:
    project = pyproject["project"]
    entries = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        entries.extend(extra)
    for group in pyproject.get("dependency-groups", {}).values():
        entries.extend(item for item in group if isinstance(item, str))
    return entries


def violations(versions: dict[str, str], requirements: dict[str, list[str]]) -> list[str]:
    found = []
    for member, entries in requirements.items():
        for entry in entries:
            name, specifier = parse_requirement(entry)
            if name in versions and specifier != expected_range(versions[name]):
                found.append(f"{member}: {entry!r} should be {name}{expected_range(versions[name])}")
    return found


def _internal() -> list[tuple[str, str, str, str]]:
    found = members(REPO)
    versions = {name: data["project"]["version"] for name, data in found.items()}
    return [
        (member, entry, name, versions[name])
        for member, data in found.items()
        for entry in _entries(data)
        for name in [parse_requirement(entry)[0]]
        if name in versions
    ]


def test_expected_range() -> None:
    assert expected_range("0.7.0") == ">=0.7.0,<0.8"
    assert expected_range("0.3.2") == ">=0.3.0,<0.4"
    assert expected_range("1.2.9") == ">=1.2.0,<1.3"


@pytest.mark.parametrize(("member", "entry", "name", "version"), _internal())
def test_every_internal_requirement_follows_the_rule(member: str, entry: str, name: str, version: str) -> None:
    _, specifier = parse_requirement(entry)
    assert specifier == expected_range(version), f"{member}: {entry!r} should be {name}{expected_range(version)}"


def test_extras_do_not_break_the_rule() -> None:
    assert parse_requirement("okf-ext[schemas]>=0.5.0,<0.6") == ("okf-ext", ">=0.5.0,<0.6")


def test_a_range_excluding_the_current_version_fails() -> None:
    assert violations({"a": "0.4.0"}, {"b": ["a>=0.3.0,<0.4"]}) == ["b: 'a>=0.3.0,<0.4' should be a>=0.4.0,<0.5"]
    assert violations({"a": "0.4.0"}, {"b": ["a>=0.4.0,<0.5"]}) == []
