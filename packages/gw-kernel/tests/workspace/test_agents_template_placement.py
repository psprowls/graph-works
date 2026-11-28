from __future__ import annotations

from pathlib import Path

import gw_kernel

ASSETS = Path(gw_kernel.__file__).parent / "workspace" / "assets"
LAYOUT_TEMPLATE = ASSETS / "conventions" / "layout.md.template"
PIPELINE_TEMPLATE = ASSETS / "conventions" / "pipeline.md.template"
CLI_TEMPLATE = ASSETS / "conventions" / "cli.md.template"


def test_agents_template_describes_computed_placement() -> None:
    layout = LAYOUT_TEMPLATE.read_text(encoding="utf-8")
    pipeline = PIPELINE_TEMPLATE.read_text(encoding="utf-8")
    assert "`{{CONFIG_DIR}}/worktrees/` — one worktree per code-touching work item" in layout
    assert "created, refreshed and removed only by `gw work place`" in layout
    assert "`place`" in CLI_TEMPLATE.read_text(encoding="utf-8")
    assert "`phase`, `work_status`, `repo`, `start_sha`, `affects`, `depends_on`" in pipeline
    for template in sorted(ASSETS.rglob("*.template")):
        text = template.read_text(encoding="utf-8")
        for retired in ("record-placement", "`worktree`, `branch`", "feature-work worktrees"):
            assert retired not in text, f"{retired!r} in {template.name}"


def test_conventions_describe_whole_work_item_ingest() -> None:
    cli = CLI_TEMPLATE.read_text(encoding="utf-8")
    ops = (ASSETS / "conventions" / "wiki-operations.md.template").read_text(encoding="utf-8")
    assert "`ingest-brief`, `ingest-queue`" in cli
    assert "/gw:ingest <work-path>" in ops
    assert "gw work ingest-brief <work-path> --json" in ops
    assert "`source_kind: work-item`" in ops
