"""`stage_gate.evaluate`: the commit gate, the receipt gate and the bypass matched against their verdict."""

from __future__ import annotations

from pathlib import Path

import pytest
from _gate_helpers import mint_receipt
from conftest import GateEnv, git
from gw_kernel.workspace import provenance
from gw_kernel.workspace.bundle import load_workspace_bundle
from gw_orchestrate import gate_git
from gw_orchestrate.stage_gate import GateBypass, GateResult, evaluate
from gw_pipeline.placement_resolve import item_placement
from work_tracker_okf.items import IGNORE, load_items

_DEFAULT = object()


def _evaluate(
    env: GateEnv,
    *,
    repo: object = _DEFAULT,
    placed: bool = True,
    repo_name: str | None = "code",
    skip_gate: str | None = None,
    skip_reason: str | None = None,
    actor: str | None = None,
) -> GateResult:
    items = {item.path: item for item in load_items(load_workspace_bundle(env.layout, ignore=IGNORE))}
    item = items[env.path]
    placement = item_placement(env.layout, item, items, repo_name="code") if placed else None
    resolved: Path | None = env.main if repo is _DEFAULT else repo  # type: ignore[assignment]
    return evaluate(
        env.layout,
        item,
        placement=placement,
        repo=resolved,
        repo_note=None if resolved is not None else "none declared",
        repo_name=repo_name,
        skip_gate=skip_gate,
        skip_reason=skip_reason,
        actor=actor,
    )


def _commit(env: GateEnv) -> None:
    (env.repo / "packages/a/y.py").write_text("y", encoding="utf-8", newline="\n")
    git(env.repo, "add", "-A")
    git(env.repo, "commit", "-qm", "work")


def _dirty(env: GateEnv) -> None:
    (env.repo / "packages/a/z.py").write_text("z", encoding="utf-8", newline="\n")


def _net_zero(env: GateEnv) -> None:
    """Commit work under `affects` and revert it: commits exist, no file differs."""
    _commit(env)
    git(env.repo, "revert", "--no-edit", "HEAD")


@pytest.mark.parametrize(
    "code", ["no-affects", "no-repo", "worktree-missing", "uncommitted-work", "no-commits", "no-affects-touched"]
)
def test_commit_gate_refusals_fire_in_order(env: GateEnv, code: str) -> None:
    """Each setup also trips every later signal it can, so the earlier code winning pins the order."""
    kwargs: dict[str, object] = {}
    if code == "no-affects":
        env.set_affects([])
        kwargs = {"repo": None, "placed": False}
    elif code == "no-repo":
        kwargs = {"repo": None, "placed": False}
    elif code == "worktree-missing":
        _dirty(env)
        kwargs = {"placed": False}
    elif code == "uncommitted-work":
        _dirty(env)
    elif code == "no-affects-touched":
        _net_zero(env)
    result = _evaluate(env, **kwargs)  # type: ignore[arg-type]
    assert (result.refusal, result.form) == (code, "gate")
    assert result.warnings == () and result.receipt is None and result.bypass is None


def test_workspace_only_item_passes_with_the_gate_note(env: GateEnv) -> None:
    env.set_affects(["gw:workspace"])
    result = _evaluate(env, repo=None, placed=False)
    assert result.refusal is None and result.form is None
    assert result.warnings[0].startswith("execute -> finish gate")


def test_a_pass_needs_a_receipt(env: GateEnv) -> None:
    _commit(env)
    refused = _evaluate(env)
    assert (refused.refusal, refused.form) == ("no-gate-receipt", "gate")
    mint_receipt(env, tree=env.tree)
    passed = _evaluate(env)
    assert passed.refusal is None and passed.form is None and passed.receipt is not None
    assert passed.warnings[0].startswith("gate receipt: ")


def test_undeclared_repository_refuses_no_gate_configured(env: GateEnv) -> None:
    _commit(env)
    result = _evaluate(env, repo_name=None)
    assert result.refusal == "no-gate-configured"
    assert "not a declared repository" in result.detail


def test_bypass_after_a_pass_is_unused(env: GateEnv) -> None:
    _commit(env)
    mint_receipt(env, tree=env.tree)
    result = _evaluate(env, skip_gate="no-commits", skip_reason="r", actor="pat")
    assert (result.refusal, result.form) == ("gate-bypass-unused", "bypass-rejected")
    assert result.detail == "the gate passed; there is nothing to bypass"
    assert result.bypass is None


def test_bypass_of_another_code_is_a_mismatch(env: GateEnv) -> None:
    _dirty(env)
    result = _evaluate(env, skip_gate="no-commits", skip_reason="r", actor="pat")
    assert (result.refusal, result.form) == ("gate-bypass-mismatch", "bypass-rejected")
    assert result.detail.startswith("the gate refused uncommitted-work (")
    assert result.detail.endswith("); --skip-gate no-commits bypasses only that code")
    assert result.bypass is None


def test_bypassed_commit_code_still_needs_a_receipt(env: GateEnv) -> None:
    _dirty(env)
    result = _evaluate(env, skip_gate="uncommitted-work", skip_reason="unrelated dirt", actor="pat")
    assert (result.refusal, result.form) == ("no-gate-receipt", "receipt-under-bypass")
    assert result.bypass is None


def test_bypassed_commit_code_with_a_receipt_matches(env: GateEnv) -> None:
    _dirty(env)
    mint_receipt(env, tree=gate_git.snapshot(env.repo, git=provenance.gate_git(env.layout)).tree)
    unbypassed = _evaluate(env)
    assert unbypassed.refusal == "uncommitted-work"
    result = _evaluate(env, skip_gate="uncommitted-work", skip_reason="  unrelated dirt ", actor=" pat ")
    assert result.refusal is None and result.form is None
    assert result.bypass == GateBypass("uncommitted-work", "unrelated dirt", "pat", unbypassed.detail)
    assert result.receipt is None and result.warnings == ()
