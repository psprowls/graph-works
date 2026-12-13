"""`gw work next` reports what a dispatched worker gets of the loadout in force, as the plan decides it."""

from __future__ import annotations

from pathlib import Path

from gw_work import commands as work
from ruamel.yaml import YAML
from test_run_next import _layout, _spec, _write

FEATURE = "work/feature-a"

LOADOUT = "---\nagent: claude\nmodel: opus\nenv:\n  TOKEN: s3cr3t-value\npermission_mode: plan\n---\n"


def _use_loadout(layout, text: str = LOADOUT) -> None:
    folder = layout.root / "loadouts"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "x.md").write_text(text, encoding="utf-8", newline="\n")
    shared = layout.root / "workflow.yaml"
    yaml = YAML(typ="safe")
    data = yaml.load(shared.read_text(encoding="utf-8")) or {}
    data.setdefault("pipeline", {})["rules"] = [{"match": {}, "loadout": "x"}]
    with shared.open("w", encoding="utf-8", newline="\n") as handle:
        yaml.dump(data, handle)


def test_next_without_a_loadout_carries_none(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, FEATURE)
    _spec(layout, FEATURE)

    assert work.run_next(layout, FEATURE).loadout is None


def test_a_placed_item_in_a_reachable_worktree_warns_only_of_permission_mode(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, FEATURE)
    _spec(layout, FEATURE)
    _use_loadout(layout)

    result = work.run_next(layout, FEATURE)

    assert result.loadout is not None
    assert (result.loadout.note, result.loadout.dropped) == (True, ("permission_mode",))


def test_an_item_with_no_code_placement_warns_that_the_rest_is_dropped(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, FEATURE)
    _spec(layout, FEATURE)
    page = layout.bundle_dir / f"{FEATURE}.md"
    text = page.read_text(encoding="utf-8").replace("- packages/a", "- gw:workspace")
    page.write_text(text, encoding="utf-8", newline="\n")
    _use_loadout(layout)

    result = work.run_next(layout, FEATURE)

    assert result.loadout is not None
    assert (result.loadout.name, result.loadout.note) == ("x", False)
    assert result.loadout.dropped == ("env", "permission_mode")
    assert "s3cr3t-value" not in "".join(result.loadout.warnings)
