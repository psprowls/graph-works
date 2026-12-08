from __future__ import annotations

from guard_paths import PACKAGES, REPO


def test_guard_paths_point_at_the_repository() -> None:
    assert (REPO / "packages").is_dir()
    assert PACKAGES == REPO / "packages"
