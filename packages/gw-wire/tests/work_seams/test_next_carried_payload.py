"""`run_next`'s carried context reaches the `next_payload` projection unchanged.

Moved from gw-work's `tests/work/test_run_next_carried.py`; the `_layout`, `_write`,
`_echo`, `_boom` and `_fake` helpers are copied from there.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from gw_kernel import apply_init, plan_init
from gw_wire.work import next_payload
from gw_work import carried
from gw_work import commands as work
from gw_work.carried import Slot, SlotFill, SlotInput
from gw_work.commands import OFF_WARNING, GuidanceRequest

TODAY = date(2026, 9, 29)
EPIC = "work/epic-a"
CHILD = f"{EPIC}/children/feature-a"


def _layout(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "packages/a").mkdir(parents=True)
    layout = apply_init(plan_init(repo / ".works", today=TODAY, topic="Next")).layout
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    return layout


def _write(layout, path: str, *, type: str = "Feature", phase: str = "plan") -> None:
    page = layout.bundle_dir / f"{path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: {type}\ntitle: {path}\ndescription: d\nstatus: stable\nwork_status: open\n"
        f"phase: {phase}\neffort: medium\nopened: 2026-08-01\nupdated: 2026-08-01\n"
        "affects:\n- packages/a\n---\n\n## Summary\nd\n\n## Plan\n\n"
        "| Action | Done when | Rationale |\n| --- | --- | --- |\n",
        encoding="utf-8",
        newline="\n",
    )


seen: list[SlotInput] = []


def _echo(inp: SlotInput) -> SlotFill:
    seen.append(inp)
    return SlotFill(lines=(f"- {inp.item.path} at {inp.stage}",), data={"n": 1})


def _boom(inp: SlotInput) -> SlotFill:
    raise OSError("git unavailable")


def _fake(monkeypatch: pytest.MonkeyPatch, produce: object) -> None:
    seen.clear()
    monkeypatch.setattr(carried, "SLOTS", (Slot("probe", "Probe", frozenset({"plan"}), produce),))  # type: ignore[arg-type]


def test_fake_producer_lines_reach_the_payload_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    _fake(monkeypatch, _echo)
    payload = next_payload(work.run_next(layout, CHILD), bundle_root=layout.bundle_dir)
    assert payload["carried_context"] == {
        "slots": {"probe": {"title": "Probe", "lines": [f"- {CHILD} at plan"], "data": {"n": 1}, "warnings": []}},
        "warnings": [],
    }


@pytest.mark.parametrize("phase", ["design", "plan", "execute"])
def test_a_child_of_an_epic_carries_the_brief(tmp_path: Path, phase: str) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD, phase=phase)
    result = work.run_next(layout, CHILD)
    brief = next(s for s in result.carried.slots if s.name == "epic_brief")
    assert brief.title == "Epic brief"
    assert brief.fill.lines[0].startswith(f"Epic: [{EPIC}](/{EPIC}.md)")
    assert brief.fill.lines[-1].startswith("Read the full epic design")  # fixture epic has no index table
    payload = next_payload(result, bundle_root=layout.bundle_dir)
    assert payload["carried_context"]["slots"]["epic_brief"]["data"]["epic"] == EPIC


def test_a_raising_producer_is_a_slot_warning_and_leaves_routing_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _layout(tmp_path)
    workflow = layout.root / "workflow.yaml"
    workflow.write_text(
        "workflow:\n  guidance: {enabled: true}\n" + workflow.read_text(encoding="utf-8"),
        encoding="utf-8",
        newline="\n",
    )
    _write(layout, CHILD)
    baseline = work.run_next(layout, CHILD, guidance=GuidanceRequest(None))
    assert baseline.guidance is not None and baseline.guidance.warnings != (OFF_WARNING,)
    _fake(monkeypatch, _boom)
    result = work.run_next(layout, CHILD, guidance=GuidanceRequest(None))
    (slot,) = result.carried.slots
    assert slot.fill == SlotFill(warnings=("probe: unavailable: git unavailable",))
    assert result.route == baseline.route
    assert result.dispatch_resolution == baseline.dispatch_resolution
    assert result.dispatch_preflight == baseline.dispatch_preflight
    before = next_payload(baseline, bundle_root=layout.bundle_dir)
    after = next_payload(result, bundle_root=layout.bundle_dir)
    before.pop("carried_context")
    after.pop("carried_context")
    assert before == after
