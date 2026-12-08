"""Repository roots for the guard tests, so no moved test counts its own parents."""

from __future__ import annotations

from pathlib import Path

REPO: Path = Path(__file__).resolve().parents[2]
PACKAGES: Path = REPO / "packages"
