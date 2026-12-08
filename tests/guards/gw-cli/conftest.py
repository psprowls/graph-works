"""The placement conformance suite's shared driver runs.

The suite lives here because every driver run executes the plugin's
`finish-receipt.py`, which no package unit hashes.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

# The suite's modules import each other by name, and xdist workers unpickle their classes by that name.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from conformance_drivers import AttendedDriver, AutoDriveDriver, RunLog
from conformance_fixture import Fixture, Oracle, build_fixture
from conformance_shared import shared_run


def _shared(tmp_path_factory: pytest.TempPathFactory, name: str, driver: Any) -> tuple[Fixture, RunLog]:
    """Run *driver* once per session: under xdist the first worker builds it, the rest read its pickle."""

    def build() -> tuple[Fixture, RunLog]:
        fx = build_fixture(tmp_path_factory.mktemp(name))
        with pytest.MonkeyPatch.context() as monkeypatch:
            return fx, driver().run(fx, Oracle(fx), monkeypatch)

    if not os.environ.get("PYTEST_XDIST_WORKER"):
        return build()
    return shared_run(name, tmp_path_factory.getbasetemp().parent / "conformance", build)  # type: ignore[no-any-return]


@pytest.fixture(scope="session")
def attended(tmp_path_factory: pytest.TempPathFactory) -> tuple[Fixture, RunLog]:
    """One attended run of the conformance epic, shared by every test that inspects it."""
    return _shared(tmp_path_factory, "attended", AttendedDriver)


@pytest.fixture(scope="session")
def auto_driven(tmp_path_factory: pytest.TempPathFactory) -> tuple[Fixture, RunLog]:
    """One auto-drive run of the same epic, shared by every test that inspects it."""
    return _shared(tmp_path_factory, "auto", AutoDriveDriver)
