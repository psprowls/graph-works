"""Core's phase sets are the stage table's (design §3.1, §5).

That no module spells one out is checked across packages by
`tests/guards/gw-kernel/test_stage_table_consumers.py`.
"""

from __future__ import annotations

from gw_kernel.guidance import claims as guidance_claims
from gw_kernel.workspace import dispatch_config, provenance
from work_tracker_okf.pipeline import (
    PACKAGED_DEFINITION,
    STAGE_TABLE,
    dispatch_phases,
    read_only_phases,
    results_phases,
)


def test_each_constant_equals_its_accessor() -> None:
    assert tuple(PACKAGED_DEFINITION.artifacts) == dispatch_config._ARTIFACT_STAGES
    assert dispatch_phases() == provenance.ACTIVE_WORK_PHASES
    assert tuple(row.stage for row in STAGE_TABLE) == guidance_claims.PIPELINE_PHASES


def test_read_only_and_results_are_complements_on_the_table() -> None:
    stages = frozenset(row.stage for row in STAGE_TABLE)
    assert read_only_phases() & results_phases() == frozenset()
    assert read_only_phases() | results_phases() == stages
