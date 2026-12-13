"""`workflow.guidance.enabled` false (the default): `run_next` assembles nothing and writes nothing."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from gw_kernel import apply_init, plan_init
from gw_kernel.workspace.errors import WorkspaceError
from gw_work import commands as work
from gw_work.commands import OFF_WARNING, GuidanceRequest

TODAY = date(2026, 9, 25)
EPIC = "work/epic-a"
CHILD = f"{EPIC}/children/feature-a"
ANSWERED = "# Decisions\n\n## D-001 — Which?\nstatus: answered\n\n**Answer:** This one.\n"


def _layout(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "packages/a").mkdir(parents=True)
    layout = apply_init(plan_init(repo / ".works", today=TODAY, topic="Next")).layout
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    return layout


def _set_guidance(layout, value: str) -> None:
    workflow = layout.root / "workflow.yaml"
    workflow.write_text(
        f"workflow:\n  guidance: {value}\n" + workflow.read_text(encoding="utf-8"),
        encoding="utf-8",
        newline="\n",
    )


def _write(layout, path: str, *, type: str = "Feature", phase: str = "design") -> None:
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


def _ledger(layout, owner: str, text: str = ANSWERED) -> None:
    ledger = layout.bundle_dir / owner / "references" / "00-decisions.md"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(text, encoding="utf-8", newline="\n")


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_off_warning_text() -> None:
    assert OFF_WARNING == "guidance off (workflow.guidance.enabled)"


def test_off_by_default_returns_the_empty_shape(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    _ledger(layout, CHILD)
    result = work.run_next(layout, CHILD, dry_run=False, guidance=GuidanceRequest("auto"))
    assert result.guidance is not None
    assert result.guidance.phase == "design"
    assert result.guidance.entries == ()
    assert result.guidance.warnings == (OFF_WARNING,)
    assert result.guidance.judged is None
    assert result.guidance.rendered == "" and result.guidance.tokens == 0
    assert result.guidance_file is None


def test_off_writes_nothing(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    _ledger(layout, CHILD)
    before = _files(layout.root)
    work.run_next(layout, CHILD, dry_run=False, guidance=GuidanceRequest("auto"))
    assert _files(layout.root) == before
    assert not (layout.bundle_dir / CHILD / "references" / "guidance-design.md").exists()
    claims = layout.cache_dir / "claims"
    assert not claims.exists() or not any(claims.iterdir())


def test_off_never_calls_assembly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    _ledger(layout, CHILD)

    def _boom(*args: object, **kwargs: object) -> object:
        raise AssertionError("assemble_guidance called while guidance is off")

    monkeypatch.setattr(work, "assemble_guidance", _boom)
    result = work.run_next(layout, CHILD, dry_run=False, guidance=GuidanceRequest("auto"))
    assert result.guidance is not None and result.guidance.warnings == (OFF_WARNING,)


def test_off_ignores_an_explicit_path(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    _ledger(layout, CHILD)
    target = tmp_path / "out" / "g.md"
    result = work.run_next(layout, CHILD, dry_run=False, guidance=GuidanceRequest(target))
    assert result.guidance_file is None
    assert not target.exists() and not (tmp_path / "out").exists()


def test_off_on_a_held_item_still_assembles_nothing(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _ledger(layout, CHILD, f"# Decisions\n\n## D-001 — question\nstatus: open\naffects: [{CHILD}]\n")
    result = work.run_next(layout, CHILD, guidance=GuidanceRequest("auto"))
    assert result.route.dispatch is None and result.guidance is None


def test_on_restores_assembly(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _set_guidance(layout, "{enabled: true}")
    _write(layout, CHILD)
    _ledger(layout, CHILD)
    result = work.run_next(layout, CHILD, dry_run=False, guidance=GuidanceRequest("auto"))
    assert result.guidance is not None
    assert [e.id for e in result.guidance.entries] == ["D-001"]
    assert result.guidance_file == layout.bundle_dir / CHILD / "references" / "guidance-design.md"


def test_invalid_value_fails_next(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _set_guidance(layout, "{enabled: maybe}")
    _write(layout, CHILD)
    _ledger(layout, CHILD)
    with pytest.raises(WorkspaceError, match=r"workflow\.guidance\.enabled: expects a boolean"):
        work.run_next(layout, CHILD, dry_run=False, guidance=GuidanceRequest("auto"))


@pytest.mark.parametrize("value", ["'on'", "'off'"])
def test_the_old_scalar_fails_next_with_the_named_error(tmp_path: Path, value: str) -> None:
    layout = _layout(tmp_path)
    _set_guidance(layout, value)
    _write(layout, CHILD)
    _ledger(layout, CHILD)
    result = work.run_next(layout, CHILD, dry_run=False, guidance=GuidanceRequest("auto"))
    # The workflow file is refused as a whole, so dispatch is blocked with the named error.
    assert result.dispatch_preflight is not None
    assert result.dispatch_preflight.endswith(
        "workflow.yaml: workflow.guidance: on|off was replaced by workflow.guidance.enabled (true/false); "
        "see also workflow.guidance.judge"
    )
    assert result.guidance is None
