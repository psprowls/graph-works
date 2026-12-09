"""`gw work integrate` merges with exact flags, restores on failure and records v2 evidence."""

import os
import shutil
import stat
from typing import get_args

import pytest
from gw_orchestrate import finish_receipt as finish_receipt_module
from gw_orchestrate import integrate as integrate_module
from gw_orchestrate.finish_receipt import FinishReceiptResult
from gw_orchestrate.integrate import IntegrateRefusal, run_integrate
from gw_pipeline import finish as finish_module
from gw_pipeline.finish import VerifiedIntegration, inspect_finish, read_finish_receipt
from gw_pipeline.test_support.finish_repos import (
    FEATURE,
    OWNER,
    TODAY,
    code_repo,
    commit_file,
    git,
    workspace,
    write_receipt,
)


def run(layout, strategy=None, apply=True, repo="code"):
    return run_integrate(layout, OWNER, repo_name=repo, strategy=strategy, today=TODAY, apply=apply)


def parents(repo, ref="HEAD"):
    return git(repo, "rev-list", "--parents", "-n", "1", ref).split()[1:]


def pristine(repo, before):
    assert git(repo, "rev-parse", "HEAD") == before
    assert git(repo, "status", "--porcelain") == ""
    for name in ("MERGE_HEAD", "SQUASH_MSG"):
        assert not (repo / git(repo, "rev-parse", "--git-path", name)).exists()


@pytest.mark.parametrize(
    ("strategy", "diverge", "parent_count"), [("ff", False, 1), ("merge", True, 2), ("squash", True, 1)]
)
def test_each_strategy_produces_its_shape_and_a_verified_receipt(tmp_path, strategy, diverge, parent_count):
    repo, source = code_repo(tmp_path)
    before = commit_file(repo, "c.txt", "main\n", "main moves") if diverge else git(repo, "rev-parse", "HEAD")
    layout = workspace(tmp_path, repo, source)

    result = run(layout, strategy)

    assert (result.refusal, result.outcome, result.applied) == (None, "integrated", True)
    assert result.result_commit == git(repo, "rev-parse", "HEAD") and len(parents(repo)) == parent_count
    if strategy == "ff":
        assert result.result_commit == git(source, "rev-parse", "HEAD")
    if strategy == "squash":
        assert git(repo, "log", "-1", "--format=%s") == "Example feature"
        assert f"Squash of {FEATURE} ({git(source, 'rev-parse', 'HEAD')}) for {OWNER}" in git(
            repo, "log", "-1", "--format=%b"
        )
    (entry,) = read_finish_receipt(layout, OWNER)[1]
    assert (entry.strategy, entry.evidence, entry.target_before) == (strategy, "verified", before)
    assert inspect_finish(layout, OWNER).complete


def test_plan_reports_the_strategy_and_its_source(tmp_path):
    repo, source = code_repo(tmp_path)
    layout = workspace(tmp_path, repo, source, finish_config="    finish:\n      strategy: merge\n")

    flagged = run(layout, "ff", apply=False)
    configured = run(layout, apply=False)

    assert (flagged.strategy, flagged.strategy_source, flagged.outcome, flagged.applied) == (
        "ff",
        "flag",
        "planned",
        False,
    )
    assert (configured.strategy, configured.strategy_source) == ("merge", "config")
    assert git(repo, "rev-parse", "HEAD") == configured.target_before


def test_unconfigured_default_is_squash(tmp_path):
    repo, source = code_repo(tmp_path)

    planned = run(workspace(tmp_path, repo, source), apply=False)

    assert (planned.strategy, planned.strategy_source) == ("squash", "default")


def test_ff_on_a_diverged_target_refuses_and_changes_nothing(tmp_path):
    repo, source = code_repo(tmp_path)
    before = commit_file(repo, "c.txt", "main\n", "main moves")
    layout = workspace(tmp_path, repo, source)

    for apply in (False, True):
        assert run(layout, "ff", apply=apply).refusal == "not-fast-forward"
    pristine(repo, before)
    assert read_finish_receipt(layout, OWNER)[0] is None


@pytest.mark.parametrize("strategy", ["merge", "squash"])
def test_conflict_refuses_lists_paths_and_restores(tmp_path, strategy):
    repo, source = code_repo(tmp_path)
    commit_file(source, "a.txt", "source side\n", "source edits a")
    before = commit_file(repo, "a.txt", "target side\n", "target edits a")

    result = run(workspace(tmp_path, repo, source), strategy)

    assert (result.refusal, result.conflicts) == ("conflict", ("a.txt",))
    pristine(repo, before)


def test_already_integrated_source_records_without_merging(tmp_path):
    repo, source = code_repo(tmp_path)
    git(repo, "merge", "--ff-only", FEATURE)
    tip = git(repo, "rev-parse", "HEAD")
    layout = workspace(tmp_path, repo, source)

    result = run(layout, "merge")

    assert (result.refusal, result.outcome) == (None, "already-integrated")
    assert git(repo, "rev-parse", "HEAD") == tip
    assert read_finish_receipt(layout, OWNER)[1][0].strategy == "ancestry"


def test_replay_after_squash_is_already_integrated(tmp_path):
    repo, source = code_repo(tmp_path)
    commit_file(repo, "c.txt", "main\n", "main moves")
    layout = workspace(tmp_path, repo, source)
    first = run(layout, "squash")

    again = run(layout, "squash")

    assert (again.refusal, again.outcome, again.result_commit) == (None, "already-integrated", first.result_commit)
    assert git(repo, "rev-parse", "HEAD") == first.result_commit


def test_squash_that_stages_nothing_refuses(tmp_path):
    # The same change landed inside a larger commit: not rediscoverable as a
    # squash (its tree also holds c.txt), and squashing again stages nothing.
    repo, source = code_repo(tmp_path)
    (repo / "b.txt").write_text("feature\n", encoding="utf-8", newline="\n")
    (repo / "c.txt").write_text("other\n", encoding="utf-8", newline="\n")
    git(repo, "add", "b.txt", "c.txt")
    git(repo, "commit", "-m", "same change landed with other work")
    before = git(repo, "rev-parse", "HEAD")

    result = run(workspace(tmp_path, repo, source), "squash")

    assert result.refusal == "nothing-to-integrate" and "accept-integration" in result.detail
    pristine(repo, before)


def test_workspace_target_code_gone():
    assert "workspace-target" not in get_args(IntegrateRefusal)


def counted_discovery(monkeypatch):
    calls = []
    real = finish_module.discover_integration

    def counting(target):
        calls.append(target.repo.name)
        return real(target)

    monkeypatch.setattr(integrate_module, "discover_integration", counting)
    monkeypatch.setattr(finish_receipt_module, "discover_integration", counting)
    return calls


def test_apply_integrated_discovers_once(tmp_path, monkeypatch):
    repo, source = code_repo(tmp_path)
    calls = counted_discovery(monkeypatch)

    assert run(workspace(tmp_path, repo, source), "squash").outcome == "integrated"
    assert len(calls) == 1


def test_apply_already_integrated_discovers_once(tmp_path, monkeypatch):
    repo, source = code_repo(tmp_path)
    git(repo, "merge", "--ff-only", FEATURE)
    calls = counted_discovery(monkeypatch)

    assert run(workspace(tmp_path, repo, source), "merge").outcome == "already-integrated"
    assert len(calls) == 1


def test_plan_only_discovers_once(tmp_path, monkeypatch):
    repo, source = code_repo(tmp_path)
    calls = counted_discovery(monkeypatch)

    assert run(workspace(tmp_path, repo, source), "squash", apply=False).outcome == "planned"
    assert len(calls) == 1


@pytest.mark.parametrize("landed", [False, True])
def test_recorder_receives_evidence_on_both_apply_paths(tmp_path, monkeypatch, landed):
    repo, source = code_repo(tmp_path)
    if landed:
        git(repo, "merge", "--ff-only", FEATURE)
    seen = []
    real = integrate_module.record_finish_in

    def wrapped(*args, **kwargs):
        seen.append(kwargs.get("evidence"))
        return real(*args, **kwargs)

    monkeypatch.setattr(integrate_module, "record_finish_in", wrapped)

    assert run(workspace(tmp_path, repo, source), "merge").refusal is None
    assert len(seen) == 1 and seen[0] is not None


def test_dirty_target_refuses(tmp_path):
    repo, source = code_repo(tmp_path)
    (repo / "stray.txt").write_text("x\n", encoding="utf-8", newline="\n")

    assert run(workspace(tmp_path, repo, source), "merge").refusal == "dirty"


def test_leftover_squash_state_refuses_dirty(tmp_path):
    repo, source = code_repo(tmp_path)
    squash_msg = repo / git(repo, "rev-parse", "--git-path", "SQUASH_MSG")
    squash_msg.write_text("someone else's squash\n", encoding="utf-8", newline="\n")

    result = run(workspace(tmp_path, repo, source), "squash")

    assert result.refusal == "dirty" and "SQUASH_MSG" in result.detail
    assert squash_msg.exists()


def test_not_at_finish_and_unknown_path_refuse(tmp_path):
    repo, source = code_repo(tmp_path)
    layout = workspace(tmp_path, repo, source, phase="execute")

    assert run(layout, "merge").refusal == "not-at-finish"
    assert run_integrate(layout, "work/nope", repo_name="code", strategy="merge", today=TODAY).refusal == "unknown-path"


def install_hook(tmp_path, name, script):
    """A POSIX hook in the directory `code_repo` points `core.hooksPath` at."""
    hooks = tmp_path / "no-hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / name
    hook.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8", newline="\n")
    hook.chmod(hook.stat().st_mode | stat.S_IEXEC)


def diverged(tmp_path):
    repo, source = code_repo(tmp_path)
    before = commit_file(repo, "c.txt", "main\n", "main moves")
    return repo, source, before


REFUSE = "echo hook-marker >&2\nexit 1"
COMMIT_HOOK = {"merge": "pre-merge-commit", "squash": "pre-commit"}


@pytest.mark.parametrize("strategy", ["merge", "squash"])
@pytest.mark.skipif(os.name == "nt", reason="POSIX hook script")
def test_rejecting_hook_restores_the_target(tmp_path, strategy):
    repo, source, before = diverged(tmp_path)
    install_hook(tmp_path, COMMIT_HOOK[strategy], REFUSE)

    result = run(workspace(tmp_path, repo, source), strategy)

    assert result.refusal == "commit-refused"
    assert "hook-marker" in result.detail and "commit hooks" in result.detail
    pristine(repo, before)


@pytest.mark.skipif(os.name == "nt", reason="POSIX hook script")
def test_commit_msg_hook_rejecting_the_merge_commit_is_commit_refused(tmp_path):
    repo, source, before = diverged(tmp_path)
    install_hook(tmp_path, "commit-msg", REFUSE)

    result = run(workspace(tmp_path, repo, source), "merge")

    assert result.refusal == "commit-refused" and "hook-marker" in result.detail
    pristine(repo, before)


@pytest.mark.parametrize("strategy", ["merge", "squash"])
@pytest.mark.parametrize("rewritten", ["b.txt", "a.txt"])  # staged by the integration, and untouched by it
@pytest.mark.skipif(os.name == "nt", reason="POSIX hook script")
def test_a_hook_that_rewrites_a_tracked_file_and_fails_is_restored(tmp_path, strategy, rewritten):
    repo, source, before = diverged(tmp_path)
    install_hook(tmp_path, COMMIT_HOOK[strategy], f"echo rewritten > {rewritten}\n{REFUSE}")

    result = run(workspace(tmp_path, repo, source), strategy)

    assert result.refusal == "commit-refused"
    assert "restoring the target failed" not in result.detail
    pristine(repo, before)


@pytest.mark.parametrize("strategy", ["merge", "squash"])
@pytest.mark.skipif(os.name == "nt", reason="POSIX hook script")
def test_an_untracked_file_a_hook_leaves_survives_and_is_named(tmp_path, strategy):
    repo, source, before = diverged(tmp_path)
    install_hook(tmp_path, COMMIT_HOOK[strategy], f"echo junk > junk.txt\n{REFUSE}")

    result = run(workspace(tmp_path, repo, source), strategy)

    assert result.refusal == "commit-refused"
    assert "restoring the target failed" in result.detail and "?? junk.txt" in result.detail
    assert (repo / "junk.txt").read_text(encoding="utf-8") == "junk\n"
    assert git(repo, "rev-parse", "HEAD") == before


@pytest.mark.parametrize("strategy", ["merge", "squash"])
@pytest.mark.skipif(os.name == "nt", reason="POSIX hook script")
def test_leftovers_named_in_the_detail_are_capped(tmp_path, strategy):
    repo, source, _before = diverged(tmp_path)
    install_hook(tmp_path, COMMIT_HOOK[strategy], f"touch j1 j2 j3 j4 j5 j6 j7\n{REFUSE}")

    result = run(workspace(tmp_path, repo, source), strategy)

    assert "?? j5" in result.detail and "?? j6" not in result.detail and "2 more" in result.detail


@pytest.mark.parametrize("strategy", ["merge", "squash"])
@pytest.mark.skipif(os.name == "nt", reason="POSIX hook script")
def test_a_commit_a_failing_hook_made_is_never_reset_away(tmp_path, strategy):
    repo, source, before = diverged(tmp_path)
    moved = "git update-ref HEAD \"$(git commit-tree 'HEAD^{tree}' -p HEAD -m hooked)\""
    install_hook(tmp_path, COMMIT_HOOK[strategy], f"echo rewritten > b.txt\n{moved}\n{REFUSE}")

    result = run(workspace(tmp_path, repo, source), strategy)

    head = git(repo, "rev-parse", "HEAD")
    assert git(repo, "log", "-1", "--format=%s") == "hooked" and parents(repo) == [before]
    assert "restoring the target failed" in result.detail and head in result.detail and before in result.detail


@pytest.mark.parametrize("strategy", ["merge", "squash"])
def test_an_edit_git_refused_to_overwrite_is_never_reset_away(tmp_path, monkeypatch, strategy):
    """No MERGE_HEAD or SQUASH_MSG: git never started, so the dirt is not gw's to discard."""
    repo, source = code_repo(tmp_path)
    commit_file(source, "a.txt", "source side\n", "source edits a")
    commit_file(repo, "c.txt", "main\n", "main moves")
    real = integrate_module.finish_git

    def edit_after_the_clean_check(cwd, *args, **kwargs):
        if args[0] == "merge" and args[1] in ("--no-ff", "--squash"):
            (repo / "a.txt").write_text("someone's edit\n", encoding="utf-8", newline="\n")
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(integrate_module, "finish_git", edit_after_the_clean_check)

    result = run(workspace(tmp_path, repo, source), strategy)

    assert result.refusal == "git-unavailable" and "restoring the target failed" in result.detail
    assert (repo / "a.txt").read_text(encoding="utf-8") == "someone's edit\n"


def test_receipt_failure_after_merge_reports_the_landed_commit(tmp_path, monkeypatch):
    repo, source = code_repo(tmp_path)
    commit_file(repo, "c.txt", "main\n", "main moves")
    monkeypatch.setattr(
        integrate_module, "record_finish_in", lambda *a, **k: FinishReceiptResult("transaction refused", False, None)
    )

    result = run(workspace(tmp_path, repo, source), "merge")

    assert (result.refusal, result.applied) == ("receipt-refused", True)
    assert result.result_commit == git(repo, "rev-parse", "HEAD") and result.result_commit in result.detail


def test_timeout_during_the_merge_restores_the_target(tmp_path, monkeypatch):
    repo, source = code_repo(tmp_path)
    before = commit_file(repo, "c.txt", "main\n", "main moves")
    real = integrate_module.finish_git

    def fake(cwd, *args, **kwargs):
        if args[0] == "merge" and "--no-ff" in args:
            real(cwd, "merge", "--no-ff", "--no-commit", args[-1], **kwargs)
            return integrate_module.GitOutcome(None, "", "timeout", "")
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(integrate_module, "finish_git", fake)

    result = run(workspace(tmp_path, repo, source), "merge")

    assert result.refusal == "git-unavailable"
    pristine(repo, before)


def test_timeout_during_the_squash_commit_restores_the_target(tmp_path, monkeypatch):
    repo, source = code_repo(tmp_path)
    before = commit_file(repo, "c.txt", "main\n", "main moves")
    real = integrate_module.finish_git

    def fake(cwd, *args, **kwargs):
        if args[0] == "commit":
            return integrate_module.GitOutcome(None, "", "timeout", "")
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(integrate_module, "finish_git", fake)

    result = run(workspace(tmp_path, repo, source), "squash")

    assert result.refusal == "git-unavailable"
    pristine(repo, before)


@pytest.mark.parametrize("strategy", ["ff", "merge", "squash"])
def test_integrates_the_observed_source_not_a_moving_ref(tmp_path, monkeypatch, strategy):
    repo, source = code_repo(tmp_path)
    if strategy != "ff":
        commit_file(repo, "c.txt", "main\n", "main moves")
    observed = git(source, "rev-parse", "HEAD")
    layout = workspace(tmp_path, repo, source)
    real = integrate_module._merge

    def source_moves_then_merge(*args, **kwargs):
        commit_file(source, "late.txt", "late\n", "committed after observation")
        return real(*args, **kwargs)

    monkeypatch.setattr(integrate_module, "_merge", source_moves_then_merge)

    result = run(layout, strategy)

    # Only the observed commit landed; the receipt cannot verify against a source that has since moved.
    assert result.source_commit == observed and result.applied
    assert not (repo / "late.txt").exists() and (repo / "b.txt").exists()
    monkeypatch.undo()

    again = run(layout, strategy)  # the late commit is integrated by the next, freshly observed run

    assert (again.refusal, again.outcome) == (None, "integrated") and (repo / "late.txt").exists()


@pytest.mark.parametrize("damage", ["malformed", "unexpected-repo", "stale-entry"])
def test_receipt_problems_refuse_before_any_git_mutation(tmp_path, damage):
    repo, source = code_repo(tmp_path)
    before = commit_file(repo, "c.txt", "main\n", "main moves")
    layout = workspace(tmp_path, repo, source)
    if damage == "malformed":
        receipt = layout.bundle_dir / OWNER / "references/04-finish-receipt.md"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text("---\nreceipt_version: 2\nintegrations: [oops\n---\n", encoding="utf-8", newline="\n")
    else:
        stale = VerifiedIntegration(
            "code" if damage == "stale-entry" else "gone",
            "old-branch" if damage == "stale-entry" else FEATURE,
            git(source, "rev-parse", "HEAD"),
            "main",
            before,
            "ancestry",
            "verified",
            None,
        )
        write_receipt(layout, [stale])

    result = run(layout, "merge")

    assert result.refusal == "receipt-refused"
    pristine(repo, before)


def test_squash_refuses_before_committing_on_a_git_without_merge_tree_write_tree(tmp_path, monkeypatch):
    repo, source = code_repo(tmp_path)
    before = commit_file(repo, "c.txt", "main\n", "main moves")
    real = finish_module.finish_git

    def old_git(cwd, *args, **kwargs):
        if args[:2] == ("merge-tree", "--write-tree"):
            return finish_module.GitOutcome(129, "", "ok", "error: unknown option `write-tree'")
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(finish_module, "finish_git", old_git)

    result = run(workspace(tmp_path, repo, source), "squash")

    assert result.refusal == "git-unavailable" and "git version" in result.detail
    pristine(repo, before)


def test_finish_honours_toolchain_git(tmp_path):
    repo, source = code_repo(tmp_path)
    layout = workspace(tmp_path, repo, source)
    log = tmp_path / "git-calls.log"
    wrapper = tmp_path / "git-wrapper"
    real_git = shutil.which("git")
    wrapper.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nexec "{real_git}" "$@"\n', encoding="utf-8", newline="\n")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    layout.local_manifest_path.write_text(f"toolchain:\n  git: {wrapper}\n", encoding="utf-8", newline="\n")

    result = run(layout, "merge")

    assert result.refusal is None
    calls = log.read_text(encoding="utf-8")
    assert "merge --no-ff" in calls and "rev-list --parents" in calls  # integrate and verification both used it


def test_decision_context_is_reloaded_after_the_merge(tmp_path, monkeypatch):
    repo, source = code_repo(tmp_path)
    commit_file(repo, "c.txt", "main\n", "main moves")
    layout = workspace(tmp_path, repo, source)
    real = integrate_module._merge

    def merge_that_edits_the_owner_page(*args, **kwargs):
        merged = real(*args, **kwargs)
        page = layout.bundle_dir / (OWNER + ".md")
        page.write_text(page.read_text(encoding="utf-8") + "\nEdited by the merge.\n", encoding="utf-8", newline="\n")
        return merged

    monkeypatch.setattr(integrate_module, "_merge", merge_that_edits_the_owner_page)

    result = run(layout, "merge")

    assert (result.refusal, result.outcome, result.applied) == (None, "integrated", True)
    assert inspect_finish(layout, OWNER).complete


def test_integrate_still_refuses_when_the_item_worktree_is_removed(tmp_path):
    repo, source = code_repo(tmp_path)
    layout = workspace(tmp_path, repo, source)
    git(repo, "worktree", "remove", "--force", str(source))

    assert run(layout, "ff").refusal == "no-target"
