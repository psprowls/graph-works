"""A workspace-only owner whose children landed code is planned and placed like a code owner."""

from __future__ import annotations

from datetime import date

import pytest
from gw_kernel.workspace.provenance import probe_git
from gw_kernel.workspace.repos import ItemRepo
from gw_orchestrate import placing
from gw_orchestrate.commands import run_orchestrate, session_name
from gw_orchestrate.finish_receipt import run_record_finish
from gw_orchestrate.observation import observe
from gw_orchestrate.stage_advance import AdvanceRequest, run_stage_advance
from gw_pipeline.finish import VerifiedIntegration, receipt_entry_data
from gw_pipeline.placement import NullNotifier
from okf_ext.shape import load_sections
from okf_io import load_bundle, parse
from work_tracker_okf.filing import FilingSeed, apply, plan_filing
from work_tracker_okf.items import load_items

TODAY = date(2026, 12, 8)


class Env:
    def __init__(self, layout, repo):
        self.layout = layout
        self.repo = repo

    def git(self, *args, cwd=None):
        result = probe_git(self.repo if cwd is None else cwd, *args)
        assert result.returncode == 0, result
        return result.stdout.strip()

    def items(self):
        return load_items(load_bundle(self.layout.bundle_dir)).by_path

    def edit(self, path, **fields):
        page = self.layout.bundle_dir / f"{path}.md"
        document = parse(page.read_text(encoding="utf-8"), path=page)
        for key, value in fields.items():
            document.set(key, value)
        page.write_text(document.serialize(), encoding="utf-8", newline="\n")

    def file(self, kind, name, parent=None, affects=(), phase=None, work_status=None):
        items = load_items(load_bundle(self.layout.bundle_dir))
        seed = FilingSeed(kind, name, "Finish test", TODAY, name=name, parent_path=parent)
        plan = plan_filing(self.layout.bundle_dir, items, seed, load_sections(self.layout.config_dir / "sections"))
        assert plan.refusal is None, plan
        apply(plan)
        fields = {"affects": list(affects)}
        if phase is not None:
            fields["phase"] = phase
        if work_status is not None:
            fields["work_status"] = work_status
        self.edit(plan.path, **fields)
        return plan.path

    def place(self, path):
        result = placing.realize(
            self.layout,
            path,
            phase="design",
            verify_only=False,
            notifier=NullNotifier(),
            occupied=lambda p: None,
            today=TODAY,
        )
        assert isinstance(result, placing.Realized), result
        return result.placement

    def chain(self, path):
        repo = ItemRepo("code", self.repo.resolve(), "sole")
        items = self.items()
        return placing.compute_chain(
            items[path], items, repo, worktrees_dir=self.layout.worktrees_dir, default_base="main"
        )

    def write_receipt(self, path, repo_name):
        entry = VerifiedIntegration(repo_name, "b", "a" * 40, "main", "c" * 40)
        lines = [f"  {'- ' if i == 0 else '  '}{k}: {v}" for i, (k, v) in enumerate(receipt_entry_data(entry).items())]
        receipt = self.layout.bundle_dir / path / "references/04-finish-receipt.md"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(
            f"---\ntype: Explanation\nreceipt_version: 2\nowner: {path}\nintegrations:\n"
            + "\n".join(lines)
            + "\n---\n",
            encoding="utf-8",
            newline="\n",
        )


def _init(env):
    env.git("config", "user.email", "finish@example.test")
    env.git("config", "user.name", "Finish Tests")
    env.git("checkout", "-B", "main")
    env.git("commit", "-m", "Initial code")


@pytest.fixture
def env(tmp_path, git_repo, code_layout):
    e = Env(code_layout, tmp_path / "code")
    _init(e)
    return e


def _landed_epic(env):
    """A `gw:workspace` Epic at finish whose one child squash-merged code into the epic branch."""
    epic = env.file("Epic", "w", affects=["gw:workspace"])
    child = env.file("Feature", "a", parent=epic, affects=["src/a.py"], phase="finish", work_status="in-progress")
    placement = env.place(child)
    (placement.worktree / "src/a.py").write_text("changed\n", encoding="utf-8", newline="\n")
    env.git("commit", "-am", "child code", cwd=placement.worktree)
    env.git("merge", "--squash", placement.branch, cwd=placement.parent_worktree)
    env.git("commit", "-m", "squash child", cwd=placement.parent_worktree)
    recorded = run_record_finish(env.layout, child, repo_name="code", today=TODAY)
    assert recorded.refusal is None, recorded
    env.edit(child, work_status="resolved", phase="done")
    env.edit(epic, phase="finish", work_status="in-progress")
    return epic, child


def test_orchestrate_dispatches_finish_for_a_workspace_epic_with_landed_code(env):
    epic, child = _landed_epic(env)
    plan = run_orchestrate(env.layout, epic).plan
    assert [(d.slug, d.phase) for d in plan.dispatches] == [(epic, "finish")], plan.blocked
    assert plan.advances == ()
    placement = plan.placements[plan.dispatches[0].key]
    assert placement.branch == env.chain(child)[-2].branch
    assert placement.parent_branch == "main"


def test_planned_placement_matches_the_dispatch_engine(env):
    epic, _child = _landed_epic(env)
    plan = run_orchestrate(env.layout, epic).plan
    planned = plan.placements[plan.dispatches[0].key]
    resolved = placing.resolve(env.layout, epic)
    assert isinstance(resolved, placing.Resolved), resolved
    computed = resolved.placement
    assert computed is not None
    assert (computed.branch, computed.worktree, computed.parent_branch, computed.parent_worktree) == (
        planned.branch,
        planned.worktree,
        planned.parent_branch,
        planned.parent_worktree,
    )


def test_workspace_epic_without_landed_code_still_advances_bare(env):
    epic = env.file("Epic", "w", affects=["gw:workspace"])
    env.file("Feature", "a", parent=epic, affects=["src/a.py"], phase="done", work_status="resolved")
    env.edit(epic, phase="finish", work_status="in-progress")
    plan = run_orchestrate(env.layout, epic).plan
    assert plan.dispatches == ()
    assert [(a.path, a.reason) for a in plan.advances] == [(epic, "epic at finish stage")]
    resolved = placing.resolve(env.layout, epic)
    assert isinstance(resolved, placing.Resolved), resolved
    assert resolved.chain == ()


def test_workspace_epic_landed_in_another_repository_has_no_placement(env, tmp_path, git_repo, declare_repos):
    other = Env(env.layout, git_repo(tmp_path / "other", {"src/b.py": "b\n"}))
    _init(other)
    declare_repos(env.layout, {"code": (env.repo, []), "other": (other.repo, [])})
    epic = env.file("Epic", "w", affects=["gw:workspace"])
    env.edit(epic, repo="code")
    child = env.file("Feature", "a", parent=epic, affects=["src/b.py"], phase="done", work_status="resolved")
    env.write_receipt(child, "other")
    env.edit(epic, phase="finish", work_status="in-progress")
    # The finish target is the epic's computed branch in `other`.
    source = env.chain(child)[-2]
    worktree = env.layout.worktrees_dir / "other" / source.branch
    other.git("worktree", "add", "-b", source.branch, str(worktree))

    plan = run_orchestrate(env.layout, epic).plan
    assert [(d.slug, d.phase) for d in plan.dispatches] == [(epic, "finish")], plan.blocked
    assert dict(plan.placements) == {}
    resolved = placing.resolve(env.layout, epic)
    assert isinstance(resolved, placing.Resolved), resolved
    assert resolved.chain == ()


def test_observe_fills_landed_for_an_empty_affects_epic(env):
    epic = env.file("Epic", "w", affects=[])
    child = env.file("Feature", "a", parent=epic, affects=["src/a.py"], phase="done", work_status="resolved")
    env.write_receipt(child, "code")
    assert observe(env.layout, epic).landed[epic] == ("code",)


def test_observe_fills_landed_for_a_live_finish_outside_the_subtree(env):
    epic = env.file("Epic", "w", affects=["gw:workspace"])
    child = env.file("Feature", "a", parent=epic, affects=["src/a.py"], phase="done", work_status="resolved")
    env.write_receipt(child, "code")
    other = env.file("Feature", "b", affects=["src/a.py"])
    assert dict(observe(env.layout, other).landed) == {}
    live = (session_name(epic, "Epic", "finish"),)
    assert dict(observe(env.layout, other, live=live).landed) == {epic: ("code",)}


def _advance(env, path):
    return run_stage_advance(env.layout, AdvanceRequest(path, today=TODAY, resolved_in=None, dry_run=False))


def test_advance_refuses_a_landed_workspace_epic_without_a_receipt(env):
    epic, _child = _landed_epic(env)
    result = _advance(env, epic)
    assert result.outcome.plan.refusal == "finish-incomplete", result
    assert "no receipt entry" in result.outcome.plan.detail
    # The receipt gate refuses either way; the route shows the landed code was seen.
    assert result.outcome.plan.route.dispatch is not None
    assert env.items()[epic].phase == "finish"


def test_advance_completes_a_landed_workspace_epic_with_a_receipt(env):
    epic, child = _landed_epic(env)
    env.git("merge", "--no-ff", "-m", "merge epic", env.chain(child)[-2].branch)
    recorded = run_record_finish(env.layout, epic, repo_name="code", today=TODAY)
    assert recorded.refusal is None, recorded
    result = _advance(env, epic)
    assert result.outcome.written, result
    transition = result.outcome.plan.transition
    assert transition is not None
    assert "resolved_in" in transition.requires
    item = env.items()[epic]
    assert item.phase == "done"
    assert item.resolved_in == env.git("rev-parse", "main")


def test_advance_still_resolves_a_workspace_epic_with_no_landed_code(env):
    epic = env.file("Epic", "w", affects=["gw:workspace"])
    env.file("Feature", "a", parent=epic, affects=["src/a.py"], phase="done", work_status="resolved")
    env.edit(epic, phase="finish", work_status="in-progress")
    result = _advance(env, epic)
    assert result.outcome.written, result
    item = env.items()[epic]
    assert item.phase == "done"
    assert item.resolved_in is None
