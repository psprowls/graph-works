"""The half of `scripts/package_units.py`'s suite that reads the real tree outside `scripts/`.

The rest is `scripts/tests/test_package_units.py`.
"""

from __future__ import annotations

import subprocess

from guard_paths import REPO
from package_units import ALIASES, UNITS, gate_manifest


def test_units_cover_every_package_dir_once() -> None:
    dirs = {p.parent.name for p in (REPO / "packages").glob("*/pyproject.toml")}
    covered = {u.name for u in UNITS} | set(ALIASES)
    assert covered == dirs
    assert len({u.name for u in UNITS}) == len(UNITS) == 20


def test_every_unit_path_exists() -> None:
    for unit in UNITS:
        for rel in (*unit.src, *unit.lint):
            assert (REPO / rel).is_dir(), (unit.name, rel)
        if unit.testpath:
            assert (REPO / unit.testpath).is_dir(), (unit.name, unit.testpath)


def test_every_unit_input_matches_a_tracked_file() -> None:
    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.splitlines()
    data = gate_manifest(REPO, cpu_count=12, jobs=3)
    for unit in data["units"]:
        for pattern in unit["inputs"]:
            prefix = pattern.removesuffix("/**")
            assert any(path.startswith(prefix + "/") for path in tracked), (unit["name"], pattern)
    # Shared patterns may match nothing until a future addition must invalidate all units.
    assert "conftest.py" in data["shared_inputs"]
