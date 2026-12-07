"""The execute -> finish gate: the commit gate, the receipt gate, and an attributed bypass matched against them.

`evaluate` answers one question and writes nothing; `stage_advance` turns the answer into its terminal
`StageAdvance` and records a matched bypass.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from gw_kernel.workspace import provenance
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.repos import declared_repositories
from gw_pipeline.gate_config import repo_gate
from gw_pipeline.placement import Placement
from gw_pipeline.placement_resolve import worktree_missing_detail
from work_tracker_okf.advance import RefusalReason
from work_tracker_okf.affects import code_affects, touches_workspace
from work_tracker_okf.items import WorkItem

from gw_orchestrate import gate_git, gate_units
from gw_orchestrate.gate_receipts import GateEvidence
from gw_orchestrate.gate_receipts import evaluate as evaluate_receipts

#: The prefix of the one gate note (a workspace-only pass), so a reader grepping
#: the coordinator's output finds it with one string.
_GATE_NOTE = "execute -> finish gate"


@dataclass(frozen=True, slots=True)
class GateBypass:
    """An attributed, per-code bypass of the execute -> finish gate. `decision_id`
    is the ledger entry it wrote; `None` on a dry run."""

    code: str
    reason: str
    actor: str
    detail: str
    decision_id: str | None = None


@dataclass(frozen=True, slots=True)
class GateVerdict:
    """The execute -> finish gate's answer. `refusal is None` is a pass; `note`
    explains a pass that evaluated nothing because the gate does not apply."""

    refusal: RefusalReason | None
    detail: str = ""
    note: str | None = None
    root: Path | None = None
    receipt: GateEvidence | None = None


RefusalForm = Literal["gate", "receipt-under-bypass", "bypass-rejected"]


@dataclass(frozen=True, slots=True)
class GateResult:
    """The whole gate's answer. `refusal is None` is a pass, or a refusal that `bypass` covers."""

    refusal: RefusalReason | None
    detail: str = ""
    form: RefusalForm | None = None
    """How stage advance builds the terminal `StageAdvance`; `None` on a pass."""
    warnings: tuple[str, ...] = ()
    """The gate's note on a pass, else empty."""
    receipt: GateEvidence | None = None
    bypass: GateBypass | None = None
    """A matched bypass; `decision_id` is `None` until the advance records it."""


def evaluate(
    layout: WorkspaceLayout,
    item: WorkItem,
    *,
    placement: Placement | None,
    repo: Path | None,
    repo_note: str | None,
    repo_name: str | None,
    skip_gate: str | None,
    skip_reason: str | None,
    actor: str | None,
) -> GateResult:
    """Run the commit gate, then the receipt gate, then match *skip_gate* against the verdict.

    The caller validates the bypass request itself: a non-`None` *skip_gate* comes with a nonblank
    *skip_reason* and *actor*.
    """
    verdict = _commit_gate(
        item,
        placement=placement,
        repo=repo,
        repo_note=repo_note,
        git=provenance.gate_git(layout),
    )
    commit_refusal = verdict.refusal
    if verdict.root is not None and (commit_refusal is None or (skip_gate is not None and commit_refusal == skip_gate)):
        # A bypassed commit-gate code never exempts the receipt: each gate is bypassable only by its own code.
        receipt_verdict = _receipt_gate(layout, item, verdict.root, repo_name)
        if commit_refusal is None:
            verdict = receipt_verdict
        elif receipt_verdict.refusal is not None:
            # the bypass covers the commit code only; the receipt refusal stands under its own code
            return GateResult(receipt_verdict.refusal, receipt_verdict.detail, "receipt-under-bypass")
    warnings = (verdict.note,) if verdict.note else ()
    if skip_gate is None:
        if verdict.refusal is not None:
            return GateResult(verdict.refusal, verdict.detail, "gate", warnings=warnings)
        return GateResult(None, warnings=warnings, receipt=verdict.receipt)
    if verdict.refusal is None:
        return GateResult("gate-bypass-unused", "the gate passed; there is nothing to bypass", "bypass-rejected")
    if verdict.refusal != skip_gate:
        return GateResult(
            "gate-bypass-mismatch",
            f"the gate refused {verdict.refusal} ({verdict.detail}); --skip-gate {skip_gate} bypasses only that code",
            "bypass-rejected",
        )
    assert skip_reason is not None and actor is not None
    return GateResult(
        None,
        warnings=warnings,
        receipt=verdict.receipt,
        bypass=GateBypass(skip_gate, skip_reason.strip(), actor.strip(), verdict.detail),
    )


def _commit_gate(
    item: WorkItem,
    *,
    placement: Placement | None,
    repo: Path | None,
    repo_note: str | None,
    git: provenance.GitExecutable | provenance.GitFailure,
) -> GateVerdict:
    """Whether the execute stage left its work, and only its work, in the item's own worktree.

    Fails **closed**; the only way past a refusal is `gw work advance --skip-gate <code> --reason ... --actor ...`.
    A `gw:workspace`-only item is the one pass that evaluates nothing.

    Order: no-affects, no-repo, worktree-missing, git-unavailable, uncommitted-work, range-unreadable,
    no-commits, no-affects-touched. The range is the item's own non-merge commits against its parent branch's
    local tip, so a refresh merge and parent-side files never count.
    """
    paths = code_affects(item.affects)
    if not paths:
        if touches_workspace(item.affects):
            return GateVerdict(
                None, note=f"{_GATE_NOTE}: workspace-only item (`gw:workspace`), no code surface to gate"
            )
        return GateVerdict(
            "no-affects",
            "the item declares no code `affects` to scope the gate to; declare them, or mark a workspace-only "
            "item with `gw:workspace`",
        )
    if repo is None:
        note = f" ({repo_note})" if repo_note else ""
        return GateVerdict("no-repo", f"no code repository resolved for {item.path}{note}")
    if placement is None:
        return GateVerdict(
            "worktree-missing",
            f"{item.path}: no computed worktree resolves in {repo}; run gw work place {item.path}",
        )
    root = placement.worktree
    if not root.is_dir():
        return GateVerdict("worktree-missing", worktree_missing_detail(item.path, placement))

    def refuse(code: RefusalReason, detail: str) -> GateVerdict:
        # the resolved root rides along so a bypassed commit refusal still reaches the receipt gate
        return GateVerdict(code, detail, root=root)

    if isinstance(git, provenance.GitFailure):
        return refuse("git-unavailable", f"no usable git ({git.cause}): {git.detail}")
    same = provenance.strict_same_repository(root, repo, git=git)
    if isinstance(same, provenance.GitFailure):
        return refuse("git-unavailable", f"cannot compare {root} with {repo} ({same.cause}): {same.detail}")
    if not same:
        return GateVerdict("worktree-missing", worktree_missing_detail(item.path, placement))
    current = provenance.strict_git(root, "branch", "--show-current", git=git)
    if isinstance(current, provenance.GitFailure):
        return refuse("git-unavailable", f"cannot read the branch of {root} ({current.cause}): {current.detail}")
    if current.strip() != placement.branch:
        return GateVerdict("worktree-missing", worktree_missing_detail(item.path, placement))
    dirty = provenance.strict_dirty_paths(root, paths, git=git)
    if isinstance(dirty, provenance.GitFailure):
        return refuse("git-unavailable", f"`git status` could not be read in {root} ({dirty.cause}): {dirty.detail}")
    if dirty:
        return refuse(
            "uncommitted-work",
            "the execute stage left uncommitted changes under `affects`: "
            + ", ".join(dirty)
            + " -- commit them (or stash what does not belong to this item), then advance again",
        )
    facts = provenance.strict_branch_range(root, base_ref=placement.parent_branch, paths=paths, git=git)
    if isinstance(facts, provenance.GitFailure):
        return refuse(
            "range-unreadable",
            f"the range {placement.parent_branch}..HEAD is unreadable in {root}: {facts.detail}",
        )
    if not facts.commits:
        return refuse(
            "no-commits",
            f"the execute stage recorded no commits of its own touching `affects` beyond {placement.parent_branch}",
        )
    if not facts.files:
        return refuse(
            "no-affects-touched",
            "the execute stage committed work but touched nothing under this item's declared "
            f"surface ({', '.join(facts.scope)}); either the work landed outside `affects` or "
            "`affects` is wrong",
        )
    return GateVerdict(None, root=root)


def _repo_name_of(layout: WorkspaceLayout, repo: Path | None) -> str | None:
    # Both callers reach this only with no `ItemRepo`, so `repo` is the non-None resolved path.
    if repo is None:  # pragma: no cover
        return None
    return next(
        (name for name, path in declared_repositories(layout).items() if path.resolve() == repo.resolve()), None
    )


def _receipt_gate(layout: WorkspaceLayout, item: WorkItem, root: Path, repo_name: str | None) -> GateVerdict:
    """Execute -> finish needs a green full-gate receipt for the tree being handed over.

    Runs only after the commit gate passed on a code item, so the tree is clean and committed.
    """
    if repo_name is None:
        return GateVerdict("no-gate-configured", f"{item.path}: its repository is not a declared repository")
    gate = repo_gate(layout, repo_name)
    if gate.full is None:
        return GateVerdict(
            "no-gate-configured",
            f"set repositories.{repo_name}.gate.full in {layout.manifest_path}, then run "
            f"`gw work gate run {item.path}`",
        )
    git = provenance.gate_git(layout)
    if isinstance(git, provenance.GitFailure):
        return GateVerdict("git-unavailable", f"no usable git ({git.cause}): {git.detail}")
    try:
        snap = gate_git.snapshot(root, git=git)
    except gate_git.GitUnavailable as exc:
        return GateVerdict("git-unavailable", str(exc))
    try:
        state = gate_units.resolve_unit_state(gate, root, snap.tree, git=git)
        if gate.units is not None:
            after = gate_git.snapshot(root, git=git)
            if after.dirty:
                return GateVerdict(
                    "uncommitted-work", "manifest command left uncommitted changes: " + ", ".join(after.dirty)
                )
            if after.tree != snap.tree:
                return GateVerdict(
                    "git-unavailable", f"manifest command changed gated tree: expected {snap.tree}, found {after.tree}"
                )
    except gate_units.ManifestError as exc:
        return GateVerdict(exc.reason, f"{repo_name}: {exc}")
    except gate_git.GitUnavailable as exc:
        return GateVerdict("git-unavailable", str(exc))
    result = evaluate_receipts(
        layout, repo=repo_name, tree=snap.tree, full_command=gate.full,
        repo_wide_command=state.manifest.repo_wide, hashes=state.hashes,
    )  # fmt: skip
    if not result.satisfied or result.evidence is None:
        missing: list[str] = []
        if result.stale and not state.manifest.implicit:
            missing.append(f"stale units: {', '.join(result.stale)}")
        if not result.repo_wide_green:
            missing.append("repo-wide checks not green on this tree")
        what = "; ".join(missing) or f"no green `{gate.full}` receipt"
        return GateVerdict(
            "no-gate-receipt",
            f"{what} for tree {snap.tree} in {repo_name}; run "
            f"`gw work gate run {item.path}` then `gw work gate wait {item.path}`",
        )
    note = "; ".join((f"gate receipt: {result.evidence.owner} run {result.evidence.run_id}", *result.warnings))
    return GateVerdict(None, note=note, receipt=result.evidence)


__all__ = ["GateBypass", "GateResult", "evaluate"]
