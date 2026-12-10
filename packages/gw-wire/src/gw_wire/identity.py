"""Plain-data projection of an interface's own identity: which CLI, which version."""

from __future__ import annotations


def version_payload(cli: str, version: str) -> dict[str, object]:
    """`gw version --json`: the distribution name and its installed version."""
    return {"cli": cli, "version": version}
