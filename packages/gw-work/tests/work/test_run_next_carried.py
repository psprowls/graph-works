"""`run_next` carries a `CarriedContext`: usable dispatch only, selected leaf, no routing effect.

The cases that read the carried context through `next_payload` live in gw-wire's
`tests/work_seams/test_next_carried_payload.py`.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from gw_kernel import apply_init, plan_init
from gw_work import carried
from gw_work import commands as work
from gw_work.carried import CarriedContext, Slot, SlotFill, SlotInput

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


def _fake(monkeypatch: pytest.MonkeyPatch, produce: object) -> None:
    seen.clear()
    monkeypatch.setattr(carried, "SLOTS", (Slot("probe", "Probe", frozenset({"plan"}), produce),))  # type: ignore[arg-type]


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_plan_dispatch_fills_the_registry_for_the_selected_leaf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    _fake(monkeypatch, _echo)
    result = work.run_next(layout, CHILD, dry_run=dry_run)  # no guidance request
    (slot,) = result.carried.slots
    assert slot.name == "probe" and slot.fill.lines == (f"- {CHILD} at plan",)
    assert seen[0].item.path == CHILD and any(i.path == CHILD for i in seen[0].items)
    assert seen[0].layout == layout and seen[0].bundle.root == layout.bundle_dir


def test_shipped_registry_at_plan_reports_no_spec_baseline(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    result = work.run_next(layout, CHILD)
    assert [(s.name, s.fill) for s in result.carried.slots] == [
        ("epic_brief", SlotFill()),
        (
            "landed_since",
            SlotFill(
                lines=("No spec baseline recorded; landed-since unavailable.",),
                data={"code_baseline": None},
            ),
        ),
    ]


def test_design_stage_carries_only_an_empty_epic_brief_without_an_epic(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD, phase="design")
    assert [(s.name, s.fill) for s in work.run_next(layout, CHILD).carried.slots] == [("epic_brief", SlotFill())]


def test_a_top_level_item_carries_an_empty_brief(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, "work/feature-top")
    brief = next(s for s in work.run_next(layout, "work/feature-top").carried.slots if s.name == "epic_brief")
    assert brief.fill == SlotFill()


def test_descend_assembles_for_the_selected_leaf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _fake(monkeypatch, _echo)
    result = work.run_next(layout, EPIC, descend=True)
    assert result.selected_path == CHILD and seen[0].item.path == CHILD


def test_a_held_item_carries_the_empty_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    ledger = layout.bundle_dir / CHILD / "references" / "00-decisions.md"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(
        f"# Decisions\n\n## D-001 — q\nstatus: open\naffects: [{CHILD}]\n", encoding="utf-8", newline="\n"
    )
    _fake(monkeypatch, _echo)
    result = work.run_next(layout, CHILD)
    assert result.route.dispatch is None and result.carried == CarriedContext() and seen == []


def test_an_epic_waiting_on_children_carries_the_empty_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _fake(monkeypatch, _echo)
    assert work.run_next(layout, EPIC).carried == CarriedContext() and seen == []


def test_a_dispatch_preflight_carries_the_empty_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, "work/feature-a")
    (layout.root / "workflow.yaml").write_text(
        "version: 1\npipeline:\n  rules:\n  - match: {}\n    colour: red\n", encoding="utf-8", newline="\n"
    )
    _fake(monkeypatch, _echo)
    result = work.run_next(layout, "work/feature-a")
    assert result.dispatch_preflight is not None and result.carried == CarriedContext() and seen == []


def test_a_selected_path_absent_from_items_carries_nothing(tmp_path: Path) -> None:
    # Unreachable through `run_next`; pins `_with_carried`'s own guard.
    from dataclasses import replace

    from okf_io import load_bundle

    layout = _layout(tmp_path)
    _write(layout, CHILD)
    bare = replace(work.run_next(layout, CHILD), carried=CarriedContext())
    assert bare.route.dispatch is not None and bare.dispatch_resolution is not None
    assert work._with_carried(layout, bare, load_bundle(layout.bundle_dir), ()) is bare
