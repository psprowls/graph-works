"""Build the one `Observation` the pure planner takes, without a workspace on disk."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from gw_kernel.workspace.dispatch import DispatchRule
from gw_kernel.workspace.repos import ItemRepo
from gw_orchestrate.commands import BlockedItem, HumanCheckpoints
from gw_orchestrate.observation import Observation, Places, PlanSettings, RepositoryObservation
from gw_pipeline.decision_owner import LedgerReading, OwnerLedger
from gw_pipeline.finish import FinishPlan
from gw_pipeline.repo_context import RepositoryContext
from work_tracker_okf import decisions
from work_tracker_okf.decisions import Decision, HoldFact
from work_tracker_okf.hierarchy import decision_owner
from work_tracker_okf.items import WorkItem
from work_tracker_okf.pipeline import PACKAGED_DEFINITION, PipelineDefinition
from work_tracker_okf.snapshot import as_snapshot


def _ledgers(items: Sequence[WorkItem], bundle_root: Path, holds: Mapping[str, HoldFact]) -> LedgerReading:
    """A reading whose open decisions yield exactly *holds*."""
    owner_of = {item.path: owner for item in items if (owner := decision_owner(items, item.path)) is not None}
    assert holds.keys() <= owner_of.keys(), "a held path must name an item"
    entries: dict[str, list[Decision]] = {owner: [] for owner in owner_of.values()}
    for number, (path, fact) in enumerate(holds.items(), start=1):
        assert fact.path == path, "a hold fact is keyed by its own path"
        entries[owner_of[path]].append(
            Decision(
                id=fact.decision_id,
                number=number,
                status="open",
                affects=(path,),
                hold=None if fact.shape == "question" else fact.shape,
                phase=fact.phase,
            )
        )
    ledgers = {
        owner: OwnerLedger(owner, decisions.ledger_ref(owner).path(bundle_root), tuple(found), ())
        for owner, found in entries.items()
    }
    return LedgerReading(owner_of, ledgers)


def observation(
    items: Sequence[WorkItem],
    root: str,
    *,
    dispatch_rules: tuple[DispatchRule, ...] = (),
    max_parallel: int = 2,
    max_attend: int = 1,
    supervise_merges: bool = False,
    definition: PipelineDefinition = PACKAGED_DEFINITION,
    live: tuple[str, ...] = (),
    holds: Mapping[str, HoldFact] = {},
    stale: Mapping[str, tuple[str, ...]] = {},
    workspace: str = "/ws",
    default_base: str = "main",
    worktrees_dir: str = "/wt",
    repo_refusals: Mapping[str, BlockedItem] = {},
    item_repos: Mapping[str, ItemRepo] | None = None,
    repo_contexts: Mapping[str, RepositoryContext] = {},
    finish_plans: Mapping[str, FinishPlan] = {},
    checkpoints: Mapping[str, HumanCheckpoints] = {},
    override: ItemRepo | None = None,
    reaches: Callable[[Path], bool] | None = None,
) -> Observation:
    """One observation of *items* planned at *root*. With `item_repos=None` no item has a code repository."""
    snapshot = as_snapshot(items)
    if item_repos is None:
        item_repos = {item.path: ItemRepo(None, None, "fallback") for item in snapshot}
    return Observation(
        items=snapshot,
        root=root,
        live=live,
        settings=PlanSettings(
            dispatch_rules=dispatch_rules,
            max_parallel=max_parallel,
            definition=definition,
            max_attend=max_attend,
            supervise_merges=supervise_merges,
        ),
        places=Places(workspace=workspace, worktrees_dir=worktrees_dir, default_base=default_base, reaches=reaches),
        repositories=RepositoryObservation(
            item_repos=item_repos,
            contexts=repo_contexts,
            refusals=repo_refusals,
            notes=(),
            root=override or item_repos.get(root) or ItemRepo(None, None, "sole"),
            override=override,
            code_repo=None,
            code_repo_name=None,
            code_repo_source=None,
        ),
        finish_plans=finish_plans,
        checkpoints=checkpoints,
        stale=stale,
        ledgers=_ledgers(snapshot, Path(workspace) / "okf", holds),
    )
