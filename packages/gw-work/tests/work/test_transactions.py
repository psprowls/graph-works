"""Public work transaction re-export seam under both durability tiers."""

from __future__ import annotations

import sys
from pathlib import Path

import gw_pipeline.mutate
import pytest
from gw_kernel.workspace import anchors
from gw_pipeline import transactions
from gw_work import MutationApplication, apply_mutation
from gw_work import transactions as public_transactions
from gw_work.obligations import run_obligation_add
from test_obligations import TODAY, _layout
from work_tracker_okf.retry import LostRacePolicy


@pytest.fixture(params=["posix", "windows"], autouse=True)
def tier(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Keep the public re-export identity case under both original durability tiers.

    The weak-tier anchor runs as path logic on POSIX. The strong tier needs
    POSIX directory descriptors and is skipped on Windows as before.
    """
    if request.param == "posix" and sys.platform == "win32":
        pytest.skip("the strong tier needs openat/flock/os.O_DIRECTORY, none of which exist on Windows")
    platform_name = "win32" if request.param == "windows" else "linux"
    monkeypatch.setattr(
        transactions,
        "_open_root",
        lambda root: anchors.open_anchor(root, platform_name=platform_name),
    )
    monkeypatch.setattr(
        transactions,
        "_open_absolute_directory",
        lambda path: anchors.open_absolute_anchor(path, platform_name=platform_name),
    )
    return request.param


def test_public_work_transaction_surface_reexports_the_workspace_executor() -> None:
    assert public_transactions.apply_mutation is apply_mutation
    assert public_transactions.MutationApplication is MutationApplication


def test_obligation_add_retries_snapshot_instability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout, page = _layout(tmp_path)
    pristine = page.read_bytes()
    real_copy = transactions._copy_live_entry
    raced: list[str] = []

    def race_once(root, member, destination, **kwargs):
        real_copy(root, member, destination, **kwargs)
        if member == "work/feature-a.md" and not raced:
            raced.append(member)
            with page.open("ab") as stream:
                stream.write(b"\nforeign append\n")

    real_apply = gw_pipeline.mutate.apply_mutation
    calls: list[object] = []

    def observed(layout_, plan, **kwargs):
        calls.append(plan)
        # The fixed plan is applied again, so its preimage must be true again.
        if len(calls) == 2:
            page.write_bytes(pristine)
        return real_apply(layout_, plan, **kwargs)

    sleeps: list[float] = []
    monkeypatch.setattr(transactions, "_copy_live_entry", race_once)
    monkeypatch.setattr(gw_pipeline.mutate, "apply_mutation", observed)
    monkeypatch.setitem(gw_pipeline.mutate.apply_proposal.__kwdefaults__, "policy", LostRacePolicy(sleep=sleeps.append))

    record = run_obligation_add(layout, "work/feature-a", text="Tag the release", on=TODAY, dry_run=False)

    assert record.written, record.application
    assert len(calls) == 2 and calls[0] is calls[1]
    assert raced == ["work/feature-a.md"]
    assert sleeps == [0.05]
