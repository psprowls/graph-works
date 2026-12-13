"""Everything one orchestrate run reads, gathered into one `Observation`.

Config, repository and Git evidence, finish plans, plan checkpoints, spec
staleness, execute-return journals and decision ledgers are all read here, so
nothing downstream goes back to disk for a second answer. Each decision ledger
is read once per run; the reading is not atomic across owners.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType

from gw_kernel.workspace.bundle import load_work_bundle
from gw_kernel.workspace.dispatch import DispatchRule
from gw_kernel.workspace.dispatch_artifacts import routing_items
from gw_kernel.workspace.dispatch_config import DispatchConfig, load_dispatch_config
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadout_dispatch import workspace_reaches
from gw_kernel.workspace.manifest import checked_bool, checked_int
from gw_kernel.workspace.provenance import default_base
from gw_kernel.workspace.repos import ItemRepo, resolve_item_repo
from gw_pipeline.decision_owner import LedgerReading, read_ledgers
from gw_pipeline.execute_return import pending_return
from gw_pipeline.finish import FinishPlan, descendant_receipt_repos, resolve_finish_targets
from gw_pipeline.landed import stale_by_path
from gw_pipeline.repo_context import RepositoryContext, observe_repository, repository_identity
from work_tracker_okf.affects import code_affects
from work_tracker_okf.items import WorkItem, load_items
from work_tracker_okf.pipeline import PACKAGED_DEFINITION, PipelineDefinition
from work_tracker_okf.snapshot import WorkSnapshot

from gw_orchestrate.commands import (
    BlockedItem,
    HumanCheckpoints,
    _descendants,
    read_human_checkpoints,
    session_index,
    session_name,
)


@dataclass(frozen=True, slots=True)
class PlanSettings:
    """The workspace's dispatch rules, pipeline definition and auto-drive limits."""

    dispatch_rules: tuple[DispatchRule, ...]
    max_parallel: int
    definition: PipelineDefinition = PACKAGED_DEFINITION
    max_attend: int = 1
    supervise_merges: bool = False


@dataclass(frozen=True, slots=True)
class Places:
    """The workspace checkout, the worktrees directory and the root's default base."""

    workspace: str
    worktrees_dir: str
    default_base: str
    #: Whether the launch wrapper, started in a worktree, finds this workspace (a read of manifest
    #: existence only). `None` means every worktree is reachable.
    reaches: Callable[[Path], bool] | None = None


@dataclass(frozen=True, slots=True)
class RepositoryObservation:
    """Which repository each item lives in, and what each repository looks like."""

    item_repos: Mapping[str, ItemRepo]
    #: Keyed by repository identity.
    contexts: Mapping[str, RepositoryContext]
    #: Repository refusals, overwritten by any pending execute return.
    refusals: Mapping[str, BlockedItem]
    #: The root's repository note, then each descendant's.
    notes: tuple[str, ...]
    root: ItemRepo
    #: The caller's `repo=` as given, unresolved; `None` without one.
    override: ItemRepo | None
    code_repo: str | None
    code_repo_name: str | None
    code_repo_source: str | None


@dataclass(frozen=True, slots=True)
class Observation:
    """One run's reading of the workspace and its repositories."""

    items: WorkSnapshot
    root: str
    live: tuple[str, ...]
    settings: PlanSettings
    places: Places
    repositories: RepositoryObservation
    finish_plans: Mapping[str, FinishPlan]
    checkpoints: Mapping[str, HumanCheckpoints]
    stale: Mapping[str, tuple[str, ...]]
    ledgers: LedgerReading
    #: Repositories each item without code `affects` has descendant code landed in; empty results are omitted.
    landed: Mapping[str, tuple[str, ...]] = MappingProxyType({})


def observe(
    layout: WorkspaceLayout,
    path: str,
    *,
    live: tuple[str, ...] = (),
    repo: Path | None = None,
    repo_name: str | None = None,
) -> Observation:
    """Read what planning *path*'s subtree needs. Mutates nothing.

    The arguments are `run_orchestrate`'s. An unknown *path* is not an error.
    """
    bundle = load_work_bundle(layout)
    config = load_dispatch_config(layout)
    items = routing_items(bundle.root, load_items(bundle), definition=config.definition)
    settings = _settings(layout, config)

    by_session, _ = session_index(items)
    live_finishes = {
        by_session[key].path
        for key in live
        if key in by_session and key == session_name(by_session[key].path, by_session[key].type, "finish")
    }
    repositories, base = _repositories(layout, items, path, live_finishes, repo=repo, repo_name=repo_name)

    subtree = {path, *(item.path for item in _descendants(items, path))}
    return Observation(
        items=items,
        root=path,
        live=live,
        settings=settings,
        places=Places(
            workspace=str(layout.root),
            worktrees_dir=str(layout.worktrees_dir.resolve()),
            default_base=base,
            reaches=lambda worktree: workspace_reaches(layout, worktree),
        ),
        repositories=repositories,
        finish_plans=_finish_plans(layout, items, subtree, live_finishes, repositories.contexts),
        checkpoints=_checkpoints(bundle.root, items, subtree),
        stale=_stale(layout, items, subtree),
        ledgers=_ledgers(items, bundle.root),
        landed=_landed(layout, items, subtree | live_finishes),
    )


def _settings(layout: WorkspaceLayout, config: DispatchConfig) -> PlanSettings:
    # Checked, not coerced. A silent `2` from a mistyped `max_parallel` is
    # indistinguishable from a deliberate `2`. Dispatch configuration is
    # independently validated by its loader.
    return PlanSettings(
        dispatch_rules=config.rules,
        definition=config.definition,
        max_parallel=checked_int(layout, "workflow.auto_drive.max_parallel"),
        max_attend=checked_int(layout, "workflow.auto_drive.max_attend"),
        supervise_merges=checked_bool(layout, "workflow.auto_drive.supervise_merges"),
    )


def _repo_refusals(
    layout: WorkspaceLayout, items: Sequence[WorkItem], root: str, root_repo: ItemRepo
) -> tuple[dict[str, BlockedItem], tuple[str, ...], dict[str, ItemRepo]]:
    """Descendant refusals, notes, and each resolved `ItemRepo`.

    Resolve ancestors and descendants independently. Untagged descendants
    retain the root's fallback (including `--repo-name`); malformed tags
    surface notes, and undeclared repository names refuse only that item.
    """
    by_path = {item.path: item for item in items}
    inherited = replace(root_repo, source="fallback", note=None)
    refusals: dict[str, BlockedItem] = {}
    notes: list[str] = []
    item_repos = {root: root_repo}
    ancestors = []
    parent = by_path.get(root)
    seen = {root}
    while parent is not None and parent.parent_path and parent.parent_path not in seen:
        seen.add(parent.parent_path)
        parent = by_path.get(parent.parent_path)
        if parent is not None:
            ancestors.append(parent)
    for node in [*ancestors, *_descendants(items, root)]:
        try:
            resolved = resolve_item_repo(layout, node, by_path, fallback=lambda: inherited)
        except WorkspaceError as exc:
            refusals[node.path] = BlockedItem(path=node.path, kind="invalid", reason=str(exc))
            continue
        if resolved.note:
            notes.append(resolved.note)
        item_repos[node.path] = resolved
    return refusals, tuple(notes), item_repos


def _repositories(
    layout: WorkspaceLayout,
    items: WorkSnapshot,
    path: str,
    live_finishes: Collection[str],
    *,
    repo: Path | None,
    repo_name: str | None,
) -> tuple[RepositoryObservation, str]:
    """The repository observation, and the default base of *path*'s repository."""
    by_path = items.by_path
    refusals: dict[str, BlockedItem] = {}
    descendant_notes: tuple[str, ...] = ()
    item_repos: dict[str, ItemRepo]
    override: ItemRepo | None = None
    if repo is not None:
        root_repo = override = ItemRepo(None, repo, "flag")
        # The explicit override is single-repository compatibility: every
        # item belongs to it, and no authored assignment is resolved.
        item_repos = dict.fromkeys(by_path, ItemRepo(None, repo.resolve(), "flag"))
    else:
        root_repo = resolve_item_repo(layout, by_path.get(path), by_path, repo_name=repo_name)
        refusals, descendant_notes, item_repos = _repo_refusals(layout, items, path, root_repo)
        # Live keys describe active work even after its page advances or when
        # the caller requests a different subtree. Never inherit that caller's
        # repository fallback for an unrelated live finish or its owners.
        for live_path in sorted(live_finishes):
            for member in (live_path, *by_path[live_path].ancestor_paths):
                if member in item_repos or member not in by_path:
                    continue
                try:
                    item_repos[member] = resolve_item_repo(layout, by_path[member], by_path)
                except WorkspaceError:
                    # The finish resolver retains this as incomplete evidence.
                    continue
        item_repos.update(
            {
                item_path: replace(selected, path=selected.path.resolve())
                for item_path, selected in item_repos.items()
                if selected.path is not None
            }
        )
    contexts: dict[str, RepositoryContext] = {}
    selected_by_identity: dict[str, list[tuple[str, ItemRepo]]] = {}
    proven_identities: dict[str, str | None] = {}
    for item_path, selected in item_repos.items():
        if selected.path is not None:
            identity = repository_identity(selected.path)
            key = identity or str(selected.path)
            proven_identities[key] = identity
            selected_by_identity.setdefault(key, []).append((item_path, selected))
    for key, selected_items in selected_by_identity.items():
        checkout = selected_items[0][1].path
        assert checkout is not None
        context = observe_repository(
            checkout,
            checkouts=(selected.path for _, selected in selected_items if selected.path is not None),
            identity=proven_identities[key],
        )
        contexts[context.identity] = context
    resolved_repo = item_repos[path].path if path in item_repos else root_repo.path
    root_context = None
    if resolved_repo is not None:
        root_context = next(
            (ctx for ctx in contexts.values() if str(resolved_repo) in ctx.checkout_usable_by_path), None
        )
    refusals.update(
        {
            item.path: BlockedItem(item.path, "invalid", "execute return is pending; inspect or resume before dispatch")
            for item in items
            if pending_return(layout, item.path) is not None
        }
    )
    observed = RepositoryObservation(
        item_repos=item_repos,
        contexts=contexts,
        refusals=refusals,
        notes=((root_repo.note,) if root_repo.note else ()) + descendant_notes,
        root=root_repo,
        override=override,
        code_repo=str(root_repo.path) if repo is not None else (str(resolved_repo) if resolved_repo else None),
        code_repo_name=root_repo.name if repo is None else None,
        code_repo_source=root_repo.source if repo is None else None,
    )
    return observed, root_context.default_base if root_context is not None else default_base(resolved_repo)


def _finish_plans(
    layout: WorkspaceLayout,
    items: WorkSnapshot,
    subtree: Collection[str],
    live_finishes: Collection[str],
    contexts: Mapping[str, RepositoryContext],
) -> dict[str, FinishPlan]:
    return {
        item.path: resolve_finish_targets(
            layout,
            items,
            item.path,
            repo_contexts=contexts,
        )
        for item in items
        if (item.path in subtree and item.phase == "finish") or item.path in live_finishes
    }


def _checkpoints(bundle_root: Path, items: WorkSnapshot, subtree: Collection[str]) -> dict[str, HumanCheckpoints]:
    return {
        item.path: read_human_checkpoints(bundle_root, item)
        for item in items
        if item.path in subtree and item.phase == "execute"
    }


def _stale(layout: WorkspaceLayout, items: WorkSnapshot, subtree: Collection[str]) -> Mapping[str, tuple[str, ...]]:
    return stale_by_path(layout, items, {item.path for item in items if item.path in subtree and item.phase == "plan"})


def _landed(layout: WorkspaceLayout, items: WorkSnapshot, members: Collection[str]) -> dict[str, tuple[str, ...]]:
    # At every phase, so the planner and the dispatch engine (`code_item_repo`) always agree.
    found = {
        item.path: descendant_receipt_repos(layout, item, items.by_path)
        for item in items
        if item.path in members and not code_affects(item.affects)
    }
    return {path: repos for path, repos in found.items() if repos}


def _ledgers(items: WorkSnapshot, bundle_root: Path) -> LedgerReading:
    return read_ledgers(items, bundle_root)


__all__ = [
    "Observation",
    "Places",
    "PlanSettings",
    "RepositoryObservation",
    "observe",
]
