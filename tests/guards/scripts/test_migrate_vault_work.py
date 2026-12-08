"""The harvested `scripts/migrate_vault_work.py` against the package module it was copied from.

The planner's own suite is `scripts/tests/test_migrate_vault_work.py`.
"""

from __future__ import annotations

import pytest
from guard_paths import REPO


def test_harvested_copy_still_matches_the_package_module() -> None:
    """While both exist, a divergence is a bug. C7 deletes the package half."""
    package_module = (
        REPO
        / "packages"
        / "work-tracker-okf"
        / "src"
        / "work_tracker_okf"
        / "migration.py"
    )
    if not package_module.exists():  # pragma: no cover -- post-C7
        pytest.skip("package module already removed by C7")
    harvested = (REPO / "scripts" / "migrate_vault_work.py").read_text(encoding="utf-8")
    original = package_module.read_text(encoding="utf-8")
    # The harvest adds a provenance paragraph to the module docstring and
    # changes nothing else, so everything from the first import onwards is equal.
    marker = "from __future__ import annotations"
    assert harvested[harvested.index(marker) :] == original[original.index(marker) :]
