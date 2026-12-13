"""The plan carries each dispatch's loadout and what that worker will not get."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from gw_kernel.workspace.dispatch import bind_loadouts, parse_rules
from gw_kernel.workspace.layout import layout_for
from gw_kernel.workspace.loadouts import run_loadout_show
from gw_orchestrate import commands as orchestrate
from test_orchestrate_plan import _code_plan, _item, _plan

ITEM = "work/feature-a"


def _resolved(root: Path, text: str) -> Any:
    path = root / "loadouts" / "x.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    resolved = run_loadout_show(layout_for(root), "x").resolved
    assert resolved is not None
    return resolved


def _rules(resolved: Any):
    rules = parse_rules([{"match": {}, "loadout": "x"}], source="/ws/dispatch.yaml", attributes=frozenset({"stage"}))
    return bind_loadouts(rules, lambda _name, _origin: resolved)


def _plan_with(resolved: Any, *, placed: bool, **kw: Any):
    items = (_item(ITEM, phase="design", has_design_artifact=False),)
    make = _code_plan if placed else _plan
    return make(items, ITEM, dispatch_rules=_rules(resolved), **kw)


CLAUDE = "---\nagent: claude\nmodel: opus\nplugins: [a@b]\nenv:\n  TOKEN: s3cr3t-value\npermission_mode: plan\n---\n"


def test_a_placed_dispatch_carries_the_loadout_identity_and_its_warnings(tmp_path: Path) -> None:
    resolved = _resolved(tmp_path, CLAUDE)

    result = _plan_with(resolved, placed=True)

    (dispatch,) = result.dispatches
    entry = result.loadouts[dispatch.key]
    assert (entry.name, entry.content_hash, entry.note) == ("x", resolved.content_hash, True)
    assert entry.dropped == ("permission_mode",)
    assert dispatch.model == "opus"


def test_a_dispatch_in_the_workspace_root_warns_that_the_rest_is_dropped(tmp_path: Path) -> None:
    result = _plan_with(_resolved(tmp_path, CLAUDE), placed=False)

    (dispatch,) = result.dispatches
    entry = result.loadouts[dispatch.key]
    assert entry.note is False
    assert entry.dropped == ("plugins", "env", "permission_mode")
    assert "s3cr3t-value" not in "".join(entry.warnings)


def test_a_worktree_the_wrapper_cannot_reach_warns_as_the_root_does(tmp_path: Path) -> None:
    seen: list[Path] = []

    def reaches(path: Path) -> bool:
        seen.append(path)
        return False

    result = _plan_with(_resolved(tmp_path, CLAUDE), placed=True, reaches=reaches)

    (dispatch,) = result.dispatches
    assert result.loadouts[dispatch.key].note is False
    assert len(seen) == 1 and seen[0] == Path(result.placements[dispatch.key].worktree)


def test_a_dispatch_without_a_loadout_has_no_entry() -> None:
    items = (_item(ITEM, phase="design", has_design_artifact=False),)

    result = _plan(items, ITEM)

    assert result.dispatches and result.loadouts == {}


def test_the_loadouts_read_through_the_result_property(tmp_path: Path) -> None:
    result = _plan_with(_resolved(tmp_path, CLAUDE), placed=True)

    wrapped = orchestrate.OrchestrateResult(plan=result)

    assert wrapped.loadouts == result.loadouts
