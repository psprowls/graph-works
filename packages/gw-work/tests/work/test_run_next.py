"""Path-native routing and transactional managed-source normalization."""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest
from gw_kernel import apply_init, plan_init
from gw_kernel.testing.transactions import assert_workspace_commit
from gw_kernel.testing.transactions import init_git as _init_git
from gw_kernel.workspace.bundle import load_workspace_bundle
from gw_kernel.workspace.commits import CommitOutcome
from gw_pipeline import transactions
from gw_work import commands as work
from okf_io import load
from work_tracker_okf import compose
from work_tracker_okf.items import IGNORE, load_items

TODAY = date(2026, 8, 23)


EPIC = "work/epic-a"


CHILD = f"{EPIC}/children/feature-a"


def _layout(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "packages/a").mkdir(parents=True)
    layout = apply_init(plan_init(repo / ".works", today=TODAY, topic="Next")).layout
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    return layout


def _write(layout, path: str, *, type: str = "Feature", phase: str = "design") -> None:
    page = layout.bundle_dir / f"{path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: {type}\ntitle: {path}\ndescription: d\nstatus: stable\nwork_status: open\n"
        f"phase: {phase}\neffort: medium\nopened: 2026-08-01\nupdated: 2026-08-01\n"
        "affects:\n- packages/a\n---\n\n## Summary\nd\n\n## Plan\n\n"
        "| Action | Done when | Rationale |\n| --- | --- | --- |\n",
        encoding="utf-8",
    )


def _spec(layout, path: str) -> Path:
    artifact = layout.bundle_dir / f"{path}/references/01-design.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("# Design\n", encoding="utf-8")
    return artifact


def test_the_stage_artifact_path_never_reads_a_title(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    path = "work/feature-ready"
    _write(layout, path, phase="plan")
    _spec(layout, path)
    artifact = layout.bundle_dir / f"{path}/references/02-plan.md"
    artifact.write_text("# Plan\n", encoding="utf-8")
    original_load = compose.load

    def reject_plan_title(source):
        if source == artifact:
            pytest.fail("_stage_artifact read a title")
        return original_load(source)

    monkeypatch.setattr(compose, "load", reject_plan_title)

    result = work.run_next(layout, path, dry_run=True)

    assert result.artifact is not None
    assert result.artifact.rel == f"{path}/references/02-plan.md"


def test_unknown_path_is_a_caller_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="work/missing"):
        work.run_next(_layout(tmp_path), "work/missing")


@pytest.mark.skipif(sys.platform != "win32", reason="exercises a Windows exclusive file handle (C4)")
def test_a_locked_member_is_named_instead_of_reported_unknown(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, "work/locked")
    page = layout.bundle_dir / "work/locked.md"

    import ctypes

    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    handle = ctypes.windll.kernel32.CreateFileW(
        str(page), GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None
    )
    assert handle != INVALID_HANDLE_VALUE
    try:
        with pytest.raises(ValueError, match=r"work/locked\.md") as excinfo:
            work.run_next(layout, "work/locked")
        assert "unknown work item" not in str(excinfo.value)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def test_next_reports_requested_and_selected_canonical_paths(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    result = work.run_next(layout, CHILD)
    assert result.requested_path == CHILD
    assert result.selected_path == CHILD


def test_descend_uses_structural_child_paths(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    result = work.run_next(layout, EPIC, descend=True)
    assert result.descent is not None and result.descent.path == (EPIC, CHILD)
    assert result.selected_path == CHILD


def test_canonical_design_artifact_plans_source_normalization(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, CHILD)
    _spec(layout, CHILD)
    result = work.run_next(layout, CHILD)
    assert [change.path for change in result.normalizations] == [CHILD]
    assert result.state.has_spec_doc is True
    assert result.artifact is not None and result.artifact.rel.endswith("references/01-design.md")


def test_live_normalization_is_one_journaled_write_and_idempotent(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _spec(layout, CHILD)
    assert work.run_regen_indexes(layout, dry_run=False).application.ok
    first = work.run_next(layout, CHILD, dry_run=False)
    second = work.run_next(layout, CHILD, dry_run=False)
    assert first.warnings == ()
    assert first.application.normalized == (CHILD,)
    assert second.application.normalized == ()
    assert [source.id for source in load(layout.bundle_dir / f"{CHILD}.md").fm.sources] == ["design"]


def test_live_normalization_retains_commit_outcome(tmp_path: Path) -> None:
    layout = apply_init(plan_init(tmp_path / "ws", today=TODAY, topic="Next")).layout
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _spec(layout, CHILD)
    assert work.run_regen_indexes(layout, dry_run=False).application.ok
    _init_git(layout.root)
    result = work.run_next(layout, CHILD, dry_run=False)
    assert result.application.normalized == (CHILD,)
    assert len(result.application.commits) == 1
    assert result.application.commits[0].status == "committed"
    assert_workspace_commit(layout.root, "workspace: normalize feature-a sources")


def test_descend_retains_both_normalization_commit_outcomes(tmp_path: Path) -> None:
    layout = apply_init(plan_init(tmp_path / "ws", today=TODAY, topic="Next")).layout
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _spec(layout, EPIC)
    _spec(layout, CHILD)
    assert work.run_regen_indexes(layout, dry_run=False).application.ok
    _init_git(layout.root)
    result = work.run_next(layout, EPIC, descend=True, dry_run=False)
    assert result.application.normalized == (EPIC, CHILD)
    assert [outcome.subject for outcome in result.application.commits] == [
        "workspace: normalize epic-a sources",
        "workspace: normalize feature-a sources",
    ]
    assert [outcome.status for outcome in result.application.commits] == ["committed", "committed"]


def test_normalization_commit_failure_keeps_apply_success_and_warns(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _spec(layout, CHILD)
    assert work.run_regen_indexes(layout, dry_run=False).application.ok
    monkeypatch.setattr(
        transactions,
        "commit_workspace",
        lambda _layout, commit, _paths, *, mode: CommitOutcome("failed", None, commit.subject, (), "hook refused"),
    )
    result = work.run_next(layout, CHILD, dry_run=False)
    assert result.application.normalized == (CHILD,)
    assert result.application.commits[0].status == "failed"
    assert result.warnings == ("workspace commit failed: hook refused",)
    assert [source.id for source in load(layout.bundle_dir / f"{CHILD}.md").fm.sources] == ["design"]


def test_live_normalization_preserves_an_authored_source_raced_after_planning(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _spec(layout, CHILD)
    assert work.run_regen_indexes(layout, dry_run=False).application.ok
    page = layout.bundle_dir / f"{CHILD}.md"
    authored = load(page)
    authored.set(
        "sources",
        [{"id": "design", "resource": "/authored/design.md", "title": "Authored design"}],
    )
    authored_bytes = authored.serialize().encode("utf-8")
    original = work.parse
    raced = False

    def inject_after_snapshot(*args, **kwargs):
        nonlocal raced
        document = original(*args, **kwargs)
        if kwargs.get("path") == page and not raced:
            page.write_bytes(authored_bytes)
            raced = True
        return document

    monkeypatch.setattr(work, "parse", inject_after_snapshot)
    result = work.run_next(layout, CHILD, dry_run=False)
    assert result.application.normalized == ()
    assert any("normalization failed" in warning for warning in result.warnings)
    assert page.read_bytes() == authored_bytes
    assert load(page).fm.sources[0].resource == "/authored/design.md"


def test_failed_ancestor_normalization_does_not_block_leaf_repair(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _spec(layout, EPIC)
    _spec(layout, CHILD)
    assert work.run_regen_indexes(layout, dry_run=False).application.ok
    epic_page = layout.bundle_dir / f"{EPIC}.md"
    authored = load(epic_page)
    authored.set("sources", [{"id": "design", "resource": "/authored/epic.md"}])
    authored_bytes = authored.serialize().encode("utf-8")
    original = work.parse
    raced = False

    def inject_after_snapshot(*args, **kwargs):
        nonlocal raced
        document = original(*args, **kwargs)
        if kwargs.get("path") == epic_page and not raced:
            epic_page.write_bytes(authored_bytes)
            raced = True
        return document

    monkeypatch.setattr(work, "parse", inject_after_snapshot)
    result = work.run_next(layout, EPIC, descend=True, dry_run=False)
    assert result.application.normalized == (CHILD,)
    assert epic_page.read_bytes() == authored_bytes
    assert load(layout.bundle_dir / f"{CHILD}.md").fm.sources[0].resource.endswith(f"/{CHILD}/references/01-design.md")


def test_open_owner_decision_blocks_exact_affected_path(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    ledger = layout.bundle_dir / f"{CHILD}/references/00-decisions.md"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(
        f"# Decisions\n\n## D-001 — question\nstatus: open\naffects: [{CHILD}]\n",
        encoding="utf-8",
    )
    result = work.run_next(layout, CHILD)
    assert result.state.hold is not None and result.state.hold.decision_id == "D-001"
    assert result.state.hold.shape == "question"
    assert result.route.dispatch is None


def _split_layout(tmp_path: Path):
    vault = tmp_path / "vault"
    (vault / ".git").mkdir(parents=True)
    code = tmp_path / "code"
    (code / "packages/a").mkdir(parents=True)
    layout = apply_init(plan_init(vault / ".works", today=TODAY, topic="Split")).layout
    layout.manifest_path.write_text(
        f'version: 1\nworkflow_config: workflow.yaml\nrepositories:\n  "code":\n    path: {json.dumps(str(code))}\n',
        encoding="utf-8",
    )
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    return layout


def test_split_topology_normalization_validates_against_the_declared_code_repo(tmp_path: Path) -> None:
    layout = _split_layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _spec(layout, CHILD)
    assert work.run_regen_indexes(layout, dry_run=False).application.ok
    result = work.run_next(layout, CHILD, dry_run=False)
    assert result.warnings == ()
    assert result.application.normalized == (CHILD,)


def test_dependency_parser_requires_complete_path_mapping() -> None:
    parsed = work.parse_dependencies([{"path": "work/feature-a", "blocks": "plan", "needs": "design"}])
    assert parsed.issues == ()
    assert parsed.edges == (work.DependencyEdge("work/feature-a", "plan", "design"),)


def _landed_plan(tmp_path: Path, *, overlap: bool = True):
    import re
    import subprocess

    def git(repo: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    repo = _init_git(tmp_path / "code")
    baseline = git(repo, "rev-parse", "HEAD")
    target = repo / "packages/a/new.py"
    target.parent.mkdir(parents=True)
    target.write_text("landed\n", encoding="utf-8", newline="\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "sibling")
    landed = git(repo, "rev-parse", "HEAD")
    layout = apply_init(plan_init(tmp_path / "workspace", today=TODAY, topic="Next")).layout
    manifest = re.sub(r"(?m)^repositories:.*\n(?:[ \t]+.*\n)*", "", layout.manifest_path.read_text(encoding="utf-8"))
    layout.manifest_path.write_text(
        manifest + f"repositories:\n  code:\n    path: {json.dumps(str(repo))}\n", encoding="utf-8", newline="\n"
    )
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD, phase="plan")
    sibling = f"{EPIC}/children/feature-sibling"
    _write(layout, sibling, phase="finish")
    for path, extra in (
        (EPIC, "repo: code\n"),
        (
            CHILD,
            f"spec_baseline:\n  code: {baseline}\ndepends_on:\n- path: {sibling}\n"
            "  blocks: execute\n  needs: resolved\n",
        ),
        (sibling, f"resolved_in: {landed}\n"),
    ):
        page = load(layout.bundle_dir / f"{path}.md")
        if path == sibling:
            page.set("work_status", "resolved")
            page.set("affects", ["packages/a" if overlap else "packages/b"])
        text = page.serialize().replace("\n---\n", "\n" + extra + "---\n", 1)
        page.path.write_text(text, encoding="utf-8", newline="\n")
    _init_git(layout.root)
    return layout, repo, sibling, landed


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_plan_item_with_an_overlapping_landed_sibling_routes_to_reconciling_spec(
    tmp_path: Path, dry_run: bool
) -> None:
    from work_tracker_okf.workflow import Dispatch, Transition

    layout, _, _, _ = _landed_plan(tmp_path)
    result = work.run_next(layout, CHILD, dry_run=dry_run)
    assert result.route.dispatch == Dispatch("plan")
    assert result.dispatch_resolution.profile.skill == "gw:reconciling-spec"
    assert result.route.on_complete == Transition(phase="plan", stamp_baseline=True)
    assert result.artifact is None


@pytest.mark.parametrize("dry_run", [True, False])
def test_run_next_evaluates_landed_since_once_per_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    import gw_pipeline.landed as landed
    from gw_pipeline.landed import landed_since

    layout, _, _, _ = _landed_plan(tmp_path)
    calls: list[str] = []
    original = landed.compare_to_baseline

    def compare(repo, ref, code):
        calls.append(ref)
        return original(repo, ref, code)

    monkeypatch.setattr(landed, "compare_to_baseline", compare)
    items = load_items(load_workspace_bundle(layout, ignore=IGNORE))
    landed_since(layout, items, next(i for i in items if i.path == CHILD))
    single = len(calls)
    assert single > 0
    calls.clear()
    work.run_next(layout, CHILD, dry_run=dry_run)
    assert len(calls) == single


def test_without_overlap_it_routes_to_writing_plans(tmp_path: Path) -> None:
    from work_tracker_okf.workflow import Dispatch

    layout, _, sibling, landed = _landed_plan(tmp_path, overlap=False)
    result = work.run_next(layout, CHILD)
    assert result.route.dispatch == Dispatch("plan")
    slot = next(s for s in result.carried.slots if s.name == "landed_since")
    assert slot.fill.data["siblings"] == [{"path": sibling, "resolved_in": landed, "overlaps": False}]


def test_descend_selects_the_stale_plan_leaf(tmp_path: Path) -> None:
    from work_tracker_okf.workflow import Dispatch

    layout, _, _, _ = _landed_plan(tmp_path)
    result = work.run_next(layout, EPIC, descend=True)
    assert result.selected_path == CHILD
    assert result.route.dispatch == Dispatch("plan")


def _count_bundle_loads(monkeypatch) -> list[int]:
    calls: list[int] = []
    real = work.load_workspace_bundle

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(work, "load_workspace_bundle", counting)
    return calls


def test_apply_mode_without_a_repair_loads_the_bundle_once(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    calls = _count_bundle_loads(monkeypatch)
    result = work.run_next(layout, CHILD, dry_run=False)
    assert result.normalizations == ()
    assert result.selected_path == CHILD
    assert len(calls) == 1


def test_apply_mode_with_a_repair_reloads_the_bundle(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="execute")
    _write(layout, CHILD)
    _spec(layout, CHILD)
    assert work.run_regen_indexes(layout, dry_run=False).application.ok
    calls = _count_bundle_loads(monkeypatch)
    result = work.run_next(layout, CHILD, dry_run=False)
    assert result.application.normalized == (CHILD,)
    assert len(calls) == 2


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("landed", [True, False])
def test_next_dispatches_finish_for_a_workspace_epic_with_landed_code(
    tmp_path: Path, landed: bool, dry_run: bool
) -> None:
    layout = _split_layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="finish")
    _write(layout, CHILD, phase="done")
    for path, key, value in ((EPIC, "affects", ["gw:workspace"]), (CHILD, "work_status", "resolved")):
        page = load(layout.bundle_dir / f"{path}.md")
        page.set(key, value)
        page.path.write_text(page.serialize(), encoding="utf-8", newline="\n")
    if landed:
        receipt = layout.bundle_dir / CHILD / "references" / "04-finish-receipt.md"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(
            f"---\ntype: Explanation\nreceipt_version: 2\nowner: {CHILD}\nintegrations:\n"
            f"  - repo: code\n    source_branch: feature/a\n    source_commit: {'a' * 40}\n"
            f"    target_branch: main\n    result_commit: {'b' * 40}\n    strategy: attested\n"
            "    evidence: accepted\n    accepted_by: Reviewer\n    reason: Reviewed integration\n---\n",
            encoding="utf-8",
            newline="\n",
        )

    result = work.run_next(layout, EPIC, dry_run=dry_run)

    assert result.route.on_complete is not None
    if landed:
        assert result.route.dispatch is not None and result.route.dispatch.stage == "finish"
        assert "resolved_in" in result.route.on_complete.requires
    else:
        assert result.route.dispatch is None
        assert result.route.on_complete.phase == "done"


def test_routing_a_code_owner_reads_no_descendant_receipts(tmp_path: Path, monkeypatch) -> None:
    layout = _layout(tmp_path)
    _write(layout, EPIC, type="Epic", phase="finish")
    _write(layout, CHILD)

    def _refuse(*args: object, **kwargs: object) -> tuple[str, ...]:
        raise AssertionError("a code owner's route must not read finish receipts")

    monkeypatch.setattr(work, "descendant_receipt_repos", _refuse)

    assert work.run_next(layout, EPIC, dry_run=True).selected_path == EPIC
    assert work.run_next(layout, EPIC, dry_run=False).selected_path == EPIC
    assert {entry.item.path for entry in work.run_work_queue(layout)} == {EPIC, CHILD}
