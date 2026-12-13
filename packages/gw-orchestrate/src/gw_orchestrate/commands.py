"""The dispatch plan: which stages run now, where, on what, saying what.

`plan()` is IO-free, mirroring `work_tracker_okf.workflow.route()`'s own split:
identical inputs produce an identical `OrchestratePlan`, and every config read,
`git` call sits in `gw_orchestrate.observation` above it. Nothing here
launches a worker -- `subagents-io` ships the dispatch value types and no
execution backend.

Placement is computed, not chosen. Every dispatch of an item with a code
repository carries `placing.compute(...)`'s `Placement` -- the item's own
worktree under `worktrees_dir/<repo>/<branch>`, parented on its enclosing
owner's computed worktree or on the repository's default base -- in
`OrchestratePlan.placements`, keyed by dispatch key, and the inert
`WorktreePlacement(worktree, branch, parent_worktree)` on the dispatch. There
is no action vocabulary, no adoption, no anchor preparation and no reader
checkout: `gw work dispatch` makes the placement real through the gw-pipeline
engine. An item with no code repository (workspace-only with no landed
descendant code, or no repository resolved) has no placement and launches in the workspace primary checkout.

The frontier walk generalizes `hierarchy.descend()` from pick-one-leaf to
collect-all, **reusing** its `child_gated` predicate, `PICK_ORDER` and
`WALK_DEPTH_CAP` rather than restating them. Admission order then puts
dependency rank (`orchestrate.rank`) ahead of `PICK_ORDER`; that is an
ordering difference between the two, never an eligibility one. `--descend`
and auto-drive disagreeing about the same item is exactly the failure that
reuse prevents, and `test_orchestrate_plan.py` pins the agreement as a property.

Nothing Orca-shaped appears in this module. The four prompt lines are
vendor-neutral; the one place a vendor command may appear is a rule's
`prompt_tail`, which lives in workspace configuration (`pipeline.py`).
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, cast

from gw_kernel.workspace.dispatch import (
    DispatchProfileError,
    DispatchResolution,
    DispatchRule,
    dispatch_attributes,
    resolve_dispatch,
)
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadout_dispatch import LoadoutDispatch, decide_loadout_dispatch
from gw_kernel.workspace.pipeline import ASK_LINE, FINDINGS_LINE
from gw_kernel.workspace.repos import ItemRepo
from gw_pipeline.decision_owner import HoldReport, LedgerReading, holds_by_path_in, open_holds_in
from gw_pipeline.finish import FinishTarget
from gw_pipeline.placement import Placement, _stable_stem, branch_name, enclosing_owner
from gw_pipeline.repo_context import RepositoryContext
from subagents_io.dispatch import PlannedDispatch, WorktreePlacement
from work_tracker_okf import decisions as _decisions
from work_tracker_okf.affects import code_affects, touches_workspace
from work_tracker_okf.asks import plan_checkpoints
from work_tracker_okf.decisions import HoldFact
from work_tracker_okf.hierarchy import PICK_ORDER, active_nonterminal_descendants, child_gated
from work_tracker_okf.items import WorkItem
from work_tracker_okf.pipeline import PipelineDefinition, dispatch_phases, read_only_phases
from work_tracker_okf.snapshot import as_snapshot
from work_tracker_okf.vocabulary import (
    PLAN_SOURCE_ID,
    TERMINAL_STATUSES,
)
from work_tracker_okf.workflow import BlockerKind, Dispatch, RouteResult, Stage, route, state_for

from gw_orchestrate.claims import (
    CODE_WRITE_PHASES,
    Claim,
    CodeScope,
    WorktreeScope,
    claims_for,
    first_conflicts,
    paths_overlap,
)
from gw_orchestrate.placing import compute, compute_chain
from gw_orchestrate.rank import dependent_counts

if TYPE_CHECKING:
    from gw_orchestrate.observation import Observation

WALK_DEPTH_CAP = 10_000

#: The phases a stage can be dispatched at: every stage-table row. `done` is terminal.
DISPATCH_PHASES: frozenset[str] = dispatch_phases()

#: The plugin skill a dispatched worker runs. Named rather than inlined so the
#: namespace has one grep-able home when the fork lands. It is a skill, not a
#: command: `commands/` did not ship to Codex, so every entry point is a skill.
DISPATCH_COMMAND = "/gw:workflow"

#: The workspace pointer a dispatched session reads at startup.
WORKSPACE_VAR = "GRAPH_WORKS_DIR"

#: Why a candidate is not dispatching. A closed vocabulary so a consumer can
#: group by it; `BlockedItem.reason` is the sentence.
BLOCKED_KINDS: frozenset[str] = frozenset(
    {
        "deps",
        "capacity",
        "affects-overlap",
        "effort-required",
        "human",
        "relay-untailed",
        "worktree-pending",
        "worktree-unprovable",
        "worktree-ambiguous",
        "decisions",
        "cross-repo-child",
        "invalid",
    }
)


@dataclass(frozen=True, slots=True)
class PlannedAdvance:
    """A node with nothing to dispatch but a transition the coordinator applies
    itself: `mode == "advance"` for a satisfied completion (an epic whose
    children are all terminal), `mode == "repair"` for an off-path phase,
    `mode == "return"` for a backwards repair (an epic at
    `finish` reopened by a child filed afterwards) -- never a transition
    `advance()` would refuse with `children-open`. It carries no placement:
    an item's worktree is computed, never relayed through an advance."""

    path: str
    reason: str
    mode: Literal["advance", "return", "repair"] = "advance"


@dataclass(frozen=True, slots=True)
class BlockedItem:
    path: str
    kind: str  # one of BLOCKED_KINDS
    reason: str


@dataclass(frozen=True, slots=True)
class HumanCheckpoints:
    """An execute plan's checkpoint reading; only `declared` has a known count."""

    status: str
    items: tuple[str, ...] = ()


def read_human_checkpoints(bundle_root: Path, item: WorkItem) -> HumanCheckpoints:
    """Read an item's plan source; missing sources and unreadable files stay distinct."""
    source = next((s for s in item.sources if s.id == PLAN_SOURCE_ID and s.resource), None)
    if source is None or source.resource is None:
        return HumanCheckpoints("no-plan")
    try:
        text = (bundle_root / source.resource.removeprefix("/")).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return HumanCheckpoints("unreadable")
    parsed = plan_checkpoints(text)
    return HumanCheckpoints(parsed.status, parsed.items)


@dataclass(frozen=True, slots=True)
class LiveFinish:
    """The auto-merge verdict for one live finish worker. It is about the item,
    not admission: the worker already runs, so no claim or slot gates it."""

    key: str
    path: str
    merge_target: str
    auto_merge: bool
    finish_targets: tuple[FinishTarget, ...]


@dataclass(frozen=True, slots=True)
class OrchestratePlan:
    path: str
    terminal: bool
    max_parallel: int
    supervise_merges: bool
    live: tuple[str, ...]
    slots_free: int
    dispatches: tuple[PlannedDispatch, ...]
    advances: tuple[PlannedAdvance, ...]
    blocked: tuple[BlockedItem, ...]
    warnings: tuple[str, ...]
    dispatch_resolutions: Mapping[str, DispatchResolution] = MappingProxyType({})
    dispatch_repos: Mapping[str, ItemRepo] = MappingProxyType({})
    placements: Mapping[str, Placement] = MappingProxyType({})
    finish_targets: Mapping[str, tuple[FinishTarget, ...]] = MappingProxyType({})
    human_checkpoints: Mapping[str, HumanCheckpoints] = field(default_factory=lambda: MappingProxyType({}))
    max_attend: int = 1
    attend_slots_free: int = 0
    live_finishes: tuple[LiveFinish, ...] = ()
    #: Dispatch key to what its loadout gives that worker; a key whose profile has no loadout is absent.
    loadouts: Mapping[str, LoadoutDispatch] = field(default_factory=lambda: MappingProxyType({}))


#: The character budget for a session name. Orca renders it in a task row and
#: a worker card; longer than this and the row elides the part that identifies
#: the item. The eight-hex tail is never what gets cut (see `session_name`).
SESSION_NAME_MAX = 64


#: Labels for dispatches sharing a phase, mapped back to that phase.
SESSION_LABELS: Mapping[str, str] = MappingProxyType({"reconcile": "plan"})


def session_name(path: str, type_: str, phase: str, *, label: str | None = None) -> str:
    """The one name a dispatched worker is known by, everywhere.

        work/epic-a/children/tech-debt-x  (TechDebt, design)
            -> gw-design-x-2f1a9c3d

    A sibling of `gw_pipeline.placement.branch_name` by construction -- same stem, different
    prefix -- so the branch a worker runs on and the session it runs in are
    visibly the same work. The kind lives in the branch segment; the phase
    lives here. Neither repeats the other.

    `label` replaces the phase head for dispatches sharing the same phase.

    Capped at `SESSION_NAME_MAX`. When the cap bites it is the *word* part
    that is truncated and the eight-hex tail that survives: the tail is the
    only thing making two same-basename siblings distinguishable, so
    trimming it would trade away exactly the property it exists to provide.
    """
    # A label distinguishes dispatches that run at the same phase.
    stem = _stable_stem(path, type_)
    head = f"gw-{label or phase}-"
    budget = SESSION_NAME_MAX - len(head)
    if len(stem) > budget:
        words, _, tail = stem.rpartition("-")
        keep = max(0, budget - len(tail) - 1)
        stem = f"{words[:keep].rstrip('-')}-{tail}" if keep else tail
    return f"{head}{stem}"


def session_index(items: Iterable[WorkItem]) -> tuple[dict[str, WorkItem], tuple[str, ...]]:
    """`session_name -> item`, over every (item, dispatchable phase) pair.

    The reverse of `session_name`, and the only reverse there is: the name
    carries a hash, so nothing recovers a path by parsing one. A few hundred
    items times four phases, computed once per plan -- cheap enough that
    caching it would be the more complicated thing.

    **Ambiguity is detected, never resolved by guessing.** Two pairs can
    collide only through an eight-hex `sha256` prefix collision or a
    `session_name` truncation collision. Either way the entry is dropped and
    a warning is returned. A `--live` key that names it then refuses the
    entire plan: its owner cannot be resolved safely, so neither affects
    nor worktree occupancy can be reserved for it.
    """
    index: dict[str, WorkItem] = {}
    collisions: dict[str, list[str]] = {}
    for item in items:
        for phase in (*sorted(DISPATCH_PHASES), *sorted(SESSION_LABELS)):
            name = session_name(
                item.path,
                item.type,
                SESSION_LABELS.get(phase, phase),
                label=phase if phase in SESSION_LABELS else None,
            )
            prior = index.get(name)
            if prior is not None and prior.path != item.path:
                collisions.setdefault(name, [prior.path]).append(item.path)
                continue
            if name in collisions:
                collisions[name].append(item.path)
                continue
            index[name] = item
    warnings: list[str] = []
    for name in sorted(collisions):
        index.pop(name, None)
        paths = ", ".join(sorted(collisions[name]))
        warnings.append(f"session name {name!r} is ambiguous ({paths}); dropped")
    return index, tuple(warnings)


def _live_phase(item: WorkItem, key: str) -> str:
    for phase in DISPATCH_PHASES:
        if session_name(item.path, item.type, phase) == key:
            return phase
    return next(
        phase
        for label, phase in SESSION_LABELS.items()
        if session_name(item.path, item.type, phase, label=label) == key
    )


#: Every route blocker kind maps into orchestrate's closed BLOCKED_KINDS.
#: A totality test makes new BlockerKind members require a classification.
BLOCKER_KIND_TO_BLOCKED: Mapping[BlockerKind, str] = MappingProxyType(
    {
        "dependencies": "deps",
        "effort-required": "effort-required",
        "hold": "decisions",
        "terminal": "human",
        "attribute-required": "human",
        "invalid": "invalid",
        "invalid-entry": "invalid",
        "done": "invalid",
        "no-children": "invalid",
        "waiting-on-children": "invalid",
        "phase-off-path": "invalid",
        "path-invalid": "invalid",
        # Appended by stage_advance, never seen by _frontier; here for totality.
        "finish-incomplete": "invalid",
    }
)


def _classify(kind: BlockerKind | None) -> str:
    """Classify a blocked route; absent blocker detail is invalid."""
    return "invalid" if kind is None else BLOCKER_KIND_TO_BLOCKED[kind]


def _frontier(
    items: Sequence[WorkItem],
    root: str,
    *,
    definition: PipelineDefinition,
    holds: Mapping[str, HoldFact] = MappingProxyType({}),
    stale: Mapping[str, tuple[str, ...]] = MappingProxyType({}),
    landed: Mapping[str, tuple[str, ...]] = MappingProxyType({}),
) -> tuple[list[tuple[WorkItem, RouteResult]], list[PlannedAdvance], list[BlockedItem]]:
    """Every actionable node at or below *root*. Cycle-safe and depth-capped.

    Recurses through `child_gated` into its non-terminal children and routes
    every non-gated node it lands on. A terminal child is skipped only when it
    has no open descendants of its own -- a resolved child with nothing open
    beneath it is a satisfied input, not a blocked item, but a resolved child
    hiding an open grandchild is walked into instead of dropped (design's axis
    2). A node whose route repairs stale state (an epic at `finish` reopened
    by a child filed afterwards) is checked *before* the `child_gated` branch,
    so the widened gate never swallows the repair.
    """
    snapshot = as_snapshot(items)
    by_path = snapshot.by_path
    if root not in by_path:
        return [], [], [BlockedItem(path=root, kind="invalid", reason=f"unknown path {root!r}")]

    candidates: list[tuple[WorkItem, RouteResult]] = []
    advances: list[PlannedAdvance] = []
    blocked: list[BlockedItem] = []

    stack: list[tuple[str, int]] = [(root, 0)]
    visited = {root}
    while stack:
        path, depth = stack.pop()
        node = by_path.get(path)
        if node is None:  # pragma: no cover -- every pushed path is `root` (checked above) or
            # drawn from `snapshot.by_parent`, which indexes the same items as `by_path`
            blocked.append(BlockedItem(path=path, kind="invalid", reason=f"unknown path {path!r}"))
            continue
        if depth >= WALK_DEPTH_CAP:
            blocked.append(
                BlockedItem(
                    path=path,
                    kind="invalid",
                    reason=f"frontier walk depth cap ({WALK_DEPTH_CAP}) reached",
                )
            )
            continue
        children = snapshot.by_parent.get(path, ())
        state = state_for(
            snapshot, path, hold=holds.get(path), stale_spec=stale.get(path, ()), landed_code=bool(landed.get(path))
        )
        if state is None:  # pragma: no cover -- `path` came out of `by_path`
            continue
        result = route(state, definition=definition)
        if result.repair is not None and tuple(b.kind for b in result.blockers) == ("phase-off-path",):
            advances.append(PlannedAdvance(path=path, reason=result.reason, mode="repair"))
            continue
        if result.repair is not None and result.repair == result.on_return:
            advances.append(PlannedAdvance(path=path, reason=result.reason, mode="return"))
            continue
        if child_gated(snapshot, node):
            for child in children:
                if child.work_status in TERMINAL_STATUSES and not active_nonterminal_descendants(snapshot, child.path):
                    continue
                if child.path in visited:
                    blocked.append(
                        BlockedItem(
                            path=path,
                            kind="invalid",
                            reason=f"parent cycle detected at {child.path!r}",
                        )
                    )
                    continue
                visited.add(child.path)
                stack.append((child.path, depth + 1))
            continue
        if result.dispatch is not None and not result.blockers:
            candidates.append((node, result))
        elif result.on_complete is not None and not result.blockers:
            advances.append(PlannedAdvance(path=path, reason=result.reason))
        else:
            first = result.blockers[0] if result.blockers else None
            reason = first.message if first is not None else result.reason
            blocked.append(BlockedItem(path=path, kind=_classify(None if first is None else first.kind), reason=reason))
    return candidates, advances, blocked


def _session_label(result: RouteResult, stale_spec: tuple[str, ...]) -> str | None:
    """Plan-stage reconcile keeps its existing session name."""
    return (
        "reconcile"
        if result.dispatch == Dispatch("plan")
        and stale_spec
        and result.on_complete is not None
        and result.on_complete.phase == "plan"
        else None
    )


def _sorted(
    candidates: list[tuple[WorkItem, RouteResult]], ranks: Mapping[str, int]
) -> list[tuple[WorkItem, RouteResult]]:
    """Admission order: most transitive dependents first (D-003), then the
    status/opened/path order `hierarchy.descend()` also uses. Order only --
    every gate below still runs for every candidate."""
    return sorted(
        candidates,
        key=lambda pair: (
            -ranks.get(pair[0].path, 0),
            PICK_ORDER.get(pair[0].work_status, 99),
            pair[0].opened,
            pair[0].path,
        ),
    )


def _descendants(items: Sequence[WorkItem], root: str) -> list[WorkItem]:
    """Every descendant of *root* at any depth and any status -- the gated
    frontier walk would not visit a terminal or non-dispatchable child."""
    children_of = as_snapshot(items).by_parent
    out: list[WorkItem] = []
    stack = list(children_of.get(root, []))
    seen = {root}
    while stack:
        node = stack.pop()
        if node.path in seen:
            continue
        seen.add(node.path)
        out.append(node)
        stack.extend(children_of.get(node.path, []))
    return out


#: The phases whose stages write only into the vault. A live worker at one of
#: these phases holds no worktree or affects claim. Bound to the stage table's `read_only` column;
#: `stage_advance.RESULTS_PHASES` reads the `results` column of the same table,
#: so the two halves of `orchestrate` still share no module-level symbol (D-001)
#: and `test_the_read_only_and_results_phases_are_complements` pins them.
READ_ONLY_PHASES: frozenset[str] = read_only_phases()


#: Every supervised worker's placement instruction (D-006). Its coordinator
#: places the stage's worktree with `gw work place` (epic D-008), so a worker neither creates, infers
#: nor states one. Appended to every dispatch, root and descendant alike, after any
#: workspace-authored tail so authored prose cannot swallow it.
WORKER_PLACEMENT_LINE = (
    "Your coordinator placed this stage's worktree with `gw work place` and launched you in it. "
    "Never create, move or switch a worktree, and run every `gw work advance` without "
    "`--worktree`/`--branch`."
)


#: Every supervised worker's sub-dispatch rule (D-001 of
#: `bug-codex-execute-fenced-by-child-run`). Orca's worker preamble offers a
#: SUB-DISPATCH recipe; following it binds the worker's terminal to a child Run,
#: after which Orca fences the worker's parent-Run checks and refuses the
#: coordinator's follow-ups. A stage fans out in-process instead. Appended to
#: every dispatch, every stage, just before `WORKER_PLACEMENT_LINE`.
NO_SUB_DISPATCH_LINE = (
    "Do not use Orca's SUB-DISPATCH: never run `orca orchestration` `run-create`, `run-use`, "
    "`task-create` or `worker-start` from this stage. When a skill asks for subagents, use your "
    "agent's native in-process subagents (Claude's Agent tool; Codex's `spawn_agent` with "
    '`fork_turns: "none"` and an explicit `model` and `reasoning_effort`), or do the work inline.'
)


def _prompt(
    *,
    path: str,
    key: str,
    phase: str,
    workspace: str,
    merge_target: str,
    tail: str | None,
    mode: str,
    execute_artifact: str,
) -> str:
    """Five vendor-neutral lines, the ask line off attend, the tail, sub-dispatch, then placement.

    The tail is substituted with `str.replace` over a fixed placeholder set
    (`path`, `key`, `phase`, `workspace`, `merge_target`, `execute_artifact`)
    rather than `str.format`: a tail is workspace-authored text that may
    legitimately contain braces, and a formatting call that can raise on user
    config is a runtime failure where a literal is harmless.

    The command and workspace lines are built from `DISPATCH_COMMAND` and
    `WORKSPACE_VAR` -- the native `graph-works` namespace, matching this
    package's own `GRAPH_WORKS_DIR`-based resolution (`discovery.py`).

    No dispatch is told to record its own placement any more, including a
    root or a main-checkout worker: the placement a worker would have named
    was the planner's requested one, not the one Orca created. The
    coordinator records the observation instead; `WORKER_PLACEMENT_LINE`
    tells the worker to stay out of it.
    """
    lines = [
        f"Run {DISPATCH_COMMAND} {path}.",
        f"{WORKSPACE_VAR}={workspace}",
        f"Dispatch key: {key}",
        "Send worker_done when the stage artifact is written and the item advanced.",
        FINDINGS_LINE,
    ]
    if mode != "attend":
        lines.append(ASK_LINE)
    if tail:
        for placeholder, value in (
            ("{path}", path),
            ("{key}", key),
            ("{phase}", phase),
            ("{workspace}", workspace),
            ("{merge_target}", merge_target),
            ("{execute_artifact}", execute_artifact),
        ):
            tail = tail.replace(placeholder, value)
        lines.append(tail)
    lines.append(NO_SUB_DISPATCH_LINE)
    lines.append(WORKER_PLACEMENT_LINE)
    return "\n".join(lines)


def _scope_label(claim: Claim) -> str:
    scope = claim.scope
    if isinstance(scope, WorktreeScope):
        return scope.path
    if isinstance(scope, CodeScope):
        return scope.path if scope.path is not None else f"{scope.repo} (whole repository)"
    return "workspace"


def _uncertain_members(affects: Sequence[str]) -> tuple[str | None, ...]:
    """Code members a live item could overlap when its repository is unknown."""
    paths = code_affects(affects)
    if paths:
        return paths
    return () if touches_workspace(affects) else (None,)


def _finish_worktrees(target: FinishTarget) -> tuple[str, ...]:
    """Every worktree a finish writes: its source and the checkout it merges into."""
    return tuple(dict.fromkeys(path for path in (target.worktree, target.target_worktree) if path))


def _live_is_attend(
    items: Sequence[WorkItem],
    item: WorkItem,
    live_phase: str,
    key: str,
    *,
    holds: Mapping[str, HoldFact],
    stale: Mapping[str, tuple[str, ...]],
    rules: tuple[DispatchRule, ...],
    warnings: list[str],
) -> bool:
    """Whether a live key counts against `max_attend` (see `plan`'s docstring)."""
    try:
        state = state_for(items, item.path, hold=holds.get(item.path), stale_spec=stale.get(item.path, ()))
        if state is None:
            raise WorkspaceError(f"no route state for {item.path!r}")
        stage = cast(Stage, live_phase)
        current = dispatch_attributes(state, Dispatch(stage))
        for has_spec, has_plan, spec_stale in itertools.product((False, True), repeat=3):
            attributes = {**current, "has_spec": has_spec, "has_plan": has_plan, "spec_stale": spec_stale}
            if resolve_dispatch(attributes, rules=rules).profile.mode == "attend":
                return True
        return False
    except WorkspaceError:  # DispatchProfileError is a WorkspaceError
        warnings.append(f"live key {key}: dispatch profile unresolvable; counted against max_attend")
        return True


def _candidate_phase(item: WorkItem, result: RouteResult) -> str:
    """The phase a `_frontier` candidate would dispatch at."""
    assert result.dispatch is not None, "every candidate carries a dispatch (see _frontier)"
    on_dispatch_phase = result.on_dispatch.phase if result.on_dispatch else None
    return item.phase or on_dispatch_phase or result.dispatch.stage


def _merge_target(placement: Placement | None, owner: WorkItem | None, base: str) -> str:
    """The branch an item merges into. With no code placement, the owner's
    integration branch has the same deterministic name in every repository."""
    if placement is not None:
        return placement.parent_branch
    return branch_name(owner.path, owner.type) if owner is not None else base


def _auto_merge(*, phase: str, mode: str, supervise_merges: bool, owner: WorkItem | None, path: str, root: str) -> bool:
    """Verdict for the coordinator's finish-relay question: only a non-root
    item merging into its owner's integration branch (never the release base,
    never the root's own finish) is auto-answered, and only when merges are
    unsupervised."""
    return phase == "finish" and mode == "relay" and not supervise_merges and owner is not None and path != root


def plan(observation: Observation) -> OrchestratePlan:
    """The whole dispatch plan for `observation.root`'s subtree. Mutates nothing, reads nothing.

    Every input is a field of *observation*; reading them is IO and happens in
    `gw_orchestrate.observation.observe()`.

    `settings.definition` is the pipeline definition every node routes with.

    Holds are every canonical path named in an *open* decision of
    `ledgers`, each at its lowest hold. A held item at any phase is blocked
    with kind `decisions`, never becomes a candidate, and therefore reserves
    nothing.

    `stale` maps canonical paths to overlapping siblings landed since the spec
    baseline.

    `places.worktrees_dir` is the layout's (resolved) worktrees directory and
    `places.default_base` the fallback default base. Every dispatch of an item whose
    repository resolves to a code repository carries
    `placing.compute(item, items, repo, worktrees_dir=..., default_base=...)`
    in `OrchestratePlan.placements` under its dispatch key, at every stage,
    with the repository's observed default base when its context is known.
    Placement is a pure function of those facts: nothing here stats a path,
    reads an inventory or chooses an action, so no placement-specific blocker
    exists. An item with no code repository (workspace-only with no landed
    descendant code in its own repository, per `landed`, or mapped in
    `repositories.item_repos` to an `ItemRepo` with no path) has no placement
    entry and claims no worktree; its dispatch launches in `places.workspace`,
    the workspace primary checkout. A candidate absent from
    `repositories.item_repos` never dispatches: it blocks `invalid`
    ("repository evidence unavailable for this item").

    A candidate whose placement chain passes through a worktree that a live or
    already-accepted dispatch holds -- typically an enclosing owner's worktree
    that a sibling's finish is merging into -- blocks `worktree-pending`
    (D-010): the engine would refresh that worktree under the merge. Every
    emitted code dispatch claims its own computed worktree; every live
    code-writing worker charges its item's computed worktree.

    `repositories.refusals` is `path -> BlockedItem` for items that may not
    dispatch for a repository reason; a refused path reserves nothing.

    `repositories.item_repos` and `repositories.contexts` select independently
    observed Git evidence for each item. Contexts are keyed by canonical
    common-directory identity. A candidate without its own evidence refuses
    locally. Affects reservations include repository identity, while capacity
    and holds remain global. When `repositories.override` is set, every
    accepted dispatch reports it in `OrchestratePlan.dispatch_repos`.

    `checkpoints` maps execute-phase item paths to their plan readings.
    Accepted execute dispatches carry those readings in
    `OrchestratePlan.human_checkpoints`, keyed by dispatch key.

    A path named by an `observation.live` key is never a dispatch candidate: it is in
    `plan.live`, holds its claims against every other candidate, and appears
    in neither `dispatches` nor `blocked` merely because its stage is still
    routable.

    `OrchestratePlan.live_finishes` has one entry per live `finish` key, in
    live order. Its `auto_merge` applies every condition about the item itself
    (frontier candidacy at `finish`, repository and finish-plan evidence, a
    resolvable `relay` profile, and `_auto_merge`) and none of the admission
    gates: claims, capacity and worktree occupancy.

    `settings.max_attend` is the separate pool for dispatches whose resolved
    profile has `mode == "attend"`; `settings.max_parallel` covers every other
    mode. A live key is attend-classified when any rule for its stage resolves
    to `attend` against the item's current non-artifact attributes and either
    value of the artifact and staleness flags. This is conservative because a
    live key retains neither its launched rule nor the artifact flags at launch;
    writing a spec or plan may change both during a run. An unresolvable
    live profile counts as attend, with a warning.
    """
    items, root, live = observation.items, observation.root, observation.live
    settings, places, repositories = observation.settings, observation.places, observation.repositories
    dispatch_rules, definition = settings.dispatch_rules, settings.definition
    max_parallel, max_attend = settings.max_parallel, settings.max_attend
    supervise_merges = settings.supervise_merges
    workspace, default_base = places.workspace, places.default_base
    item_repos, repo_contexts = repositories.item_repos, repositories.contexts
    finish_plans, checkpoints, stale = observation.finish_plans, observation.checkpoints, observation.stale
    holds = holds_by_path_in(observation.ledgers)
    landed = observation.landed
    by_path = items.by_path
    worktrees = Path(places.worktrees_dir)
    # A session name carries a hash, so nothing recovers a path by parsing
    # one -- `session_index` is the only reverse there is. Validate every
    # live owner before planning, including for an already-terminal root.
    by_session, warnings_list = session_index(items)
    unknown = tuple(dict.fromkeys(key for key in live if key not in by_session))
    if unknown:
        message = f"unknown live dispatch key(s): {', '.join(unknown)}; use exact dispatch keys emitted by orchestrate"
        if warnings_list:
            message += "; " + "; ".join(warnings_list)
        raise ValueError(message)
    warnings = [*warnings_list]

    root_item = by_path.get(root)
    if root_item is not None and (root_item.work_status in TERMINAL_STATUSES or root_item.phase == "done"):
        return OrchestratePlan(
            path=root,
            terminal=True,
            max_parallel=max_parallel,
            supervise_merges=supervise_merges,
            live=tuple(live),
            slots_free=0,
            dispatches=(),
            advances=(),
            blocked=(),
            warnings=tuple(warnings),
            max_attend=max_attend,
            attend_slots_free=0,
        )

    candidates, advances, blocked = _frontier(
        items, root, definition=definition, holds=holds, stale=stale, landed=landed
    )
    candidates = _sorted(candidates, dependent_counts(items, root))

    contexts_by_path = {
        path: context for context in repo_contexts.values() for path in {context.path, *context.checkout_usable_by_path}
    }

    def evidence(item: WorkItem) -> tuple[ItemRepo | None, RepositoryContext | None]:
        item_repo = item_repos.get(item.path)
        return item_repo, contexts_by_path.get(str(item_repo.path)) if item_repo and item_repo.path else None

    def code_repository(item: WorkItem, item_repo: ItemRepo | None) -> ItemRepo | None:
        # A workspace-only item has a code placement only where its descendants landed code in its own
        # repository: the planner's form of `gw_pipeline.finish.code_item_repo`.
        if item_repo is None:
            return None
        if touches_workspace(item.affects) and not code_affects(item.affects):
            return item_repo if item_repo.name in landed.get(item.path, ()) else None
        return item_repo

    def base_of(context: RepositoryContext | None) -> str:
        return context.default_base if context is not None else default_base

    def placement_of(item: WorkItem, item_repo: ItemRepo | None, context: RepositoryContext | None) -> Placement | None:
        repo = code_repository(item, item_repo)
        if repo is None:
            return None
        return compute(item, by_path, repo, worktrees_dir=worktrees, default_base=base_of(context))

    def has_evidence(item_repo: ItemRepo | None, context: RepositoryContext | None) -> bool:
        return item_repo is not None and (item_repo.path is None or context is not None)

    def resolve(item: WorkItem, result: RouteResult) -> DispatchResolution:
        state = state_for(items, item.path, hold=holds.get(item.path), stale_spec=stale.get(item.path, ()))
        assert state is not None and result.dispatch is not None
        return resolve_dispatch(dispatch_attributes(state, result.dispatch), rules=dispatch_rules)

    routed = {item.path: result for item, result in candidates}

    def live_finish_of(key: str, item: WorkItem) -> LiveFinish:
        item_repo, context = evidence(item)
        owner = enclosing_owner(item, by_path)
        finish = finish_plans.get(item.path)
        result = routed.get(item.path)
        auto_merge = False
        if (
            result is not None
            and _candidate_phase(item, result) == "finish"
            and item.path not in repositories.refusals
            and has_evidence(item_repo, context)
            and finish is not None
            and not finish.blockers
        ):
            try:
                mode = resolve(item, result).profile.mode
            except DispatchProfileError:
                pass
            else:
                auto_merge = _auto_merge(
                    phase="finish",
                    mode=mode,
                    supervise_merges=supervise_merges,
                    owner=owner,
                    path=item.path,
                    root=root,
                )
        return LiveFinish(
            key=key,
            path=item.path,
            merge_target=_merge_target(placement_of(item, item_repo, context), owner, base_of(context)),
            auto_merge=auto_merge,
            finish_targets=finish.targets if finish is not None else (),
        )

    live_claims: list[Claim] = []
    # `(owner, member)` for a live item whose repository is unknown; a None
    # member is the whole repository. A candidate overlapping one of these
    # in any identity refuses as `worktree-unprovable` (fail closed).
    uncertain_live: list[tuple[str, str | None]] = []
    live_worktree_owners: dict[str, set[str]] = {}
    uncertain_finish_owners: set[str] = set()
    live_attend = 0
    for key in live:
        item = by_session[key]
        live_phase = _live_phase(item, key)
        if _live_is_attend(
            items, item, live_phase, key, holds=holds, stale=stale, rules=dispatch_rules, warnings=warnings
        ):
            live_attend += 1
        mutable_worker = live_phase not in READ_ONLY_PHASES
        item_repo, context = evidence(item)
        # Only code-writing stages hold affects claims. A live reader with an
        # unknown repository cannot hide a code claim either.
        code_writer = live_phase in CODE_WRITE_PHASES
        if context is None and code_writer:
            uncertain_live.extend((item.path, member) for member in _uncertain_members(item.affects))
        # A live item with no observed repository still claims, under the `<legacy>` stand-in identity.
        identity = context.identity if context is not None else "<legacy>"
        live_claims.extend(claims_for(item.path, live_phase, identity, item.affects))
        # Live occupancy outlives fresh admission checks. A code-writing
        # worker occupies its item's computed worktree -- never whatever its
        # stamp names. Readers hold no
        # worktree claim. The live key, not an advanced item, owns phase.
        if mutable_worker:
            live_placement = placement_of(item, item_repo, context)
            if live_placement is not None:
                live_worktree_owners.setdefault(str(live_placement.worktree), set()).add(item.path)
        live_finish = finish_plans.get(item.path)
        for target in live_finish.targets if live_finish is not None else ():
            target_context = contexts_by_path.get(str(target.repo.path))
            target_identity = target_context.identity if target_context else str(target.repo.path)
            live_claims.extend(claims_for(item.path, live_phase, target_identity, item.affects))
            if mutable_worker:
                for path in _finish_worktrees(target):
                    live_worktree_owners.setdefault(path, set()).add(item.path)
        if live_phase == "finish":
            if live_finish is not None and live_finish.occupancy is not None:
                for occupied_path in live_finish.occupancy.worktrees:
                    live_worktree_owners.setdefault(occupied_path, set()).add(item.path)
                if not live_finish.occupancy.complete:
                    uncertain_finish_owners.add(item.path)
            elif (
                live_finish is None
                or not live_finish.targets
                or live_finish.blockers
                or any(target.target_worktree is None for target in live_finish.targets)
            ):
                uncertain_finish_owners.add(item.path)
    # A live item already consumes a slot and holds its claims. Re-proposing
    # it would either dispatch a duplicate (owner self-exclusion lets its own
    # claims through) or report it blocked by itself; it is neither.
    live_paths = frozenset(by_session[key].path for key in live)
    slots_free = max(0, max_parallel - (len(live) - live_attend))
    attend_slots_free = max(0, max_attend - live_attend)
    # Every observed live worktree is a write claim by each of its owners.
    live_claims.extend(
        Claim(WorktreeScope(path), "write", owner) for path, owners in live_worktree_owners.items() for owner in owners
    )

    # One ordered acceptance loop. Every reservation -- affects, a computed
    # worktree, a slot -- describes a dispatch this call actually emits,
    # never a candidate still on its way through the gates: reserving for a
    # candidate that a later gate refuses starves every overlapping sibling
    # behind it, identically on each cycle.
    accepted_claims: list[Claim] = []
    dispatches: list[PlannedDispatch] = []
    resolutions: dict[str, DispatchResolution] = {}
    dispatch_repos: dict[str, ItemRepo] = {}
    placements: dict[str, Placement] = {}
    finish_targets: dict[str, tuple[FinishTarget, ...]] = {}
    human_checkpoints: dict[str, HumanCheckpoints] = {}
    loadouts: dict[str, LoadoutDispatch] = {}

    def _emit(
        item: WorkItem,
        phase: str,
        resolution: DispatchResolution,
        worktree: WorktreePlacement,
        placement: Placement | None,
        merge_target: str,
        item_repo: ItemRepo | None,
        *,
        label: str | None = None,
        auto_merge: bool = False,
        targets: tuple[FinishTarget, ...] = (),
        claims: Sequence[Claim] = (),
    ) -> None:
        entry = resolution.profile
        key = session_name(item.path, item.type, phase, label=label)
        resolutions[key] = resolution
        finish_targets[key] = targets
        if phase == "execute" and item.path in checkpoints:
            human_checkpoints[key] = checkpoints[item.path]
        if item_repo is not None:
            dispatch_repos[key] = item_repo
        if placement is not None:
            placements[key] = placement
        if entry.loadout is not None:
            reachable = places.reaches is None or placement is None or places.reaches(Path(placement.worktree))
            loadouts[key] = decide_loadout_dispatch(entry.loadout, placed=placement is not None, reachable=reachable)
        dispatches.append(
            PlannedDispatch(
                key=key,
                slug=item.path,
                phase=phase,
                kind=item.type,
                effort=item.effort,
                skill=entry.skill,
                mode=entry.mode,
                agent=entry.agent,
                model=entry.model,
                reasoning_effort=entry.reasoning_effort,
                worktree=worktree,
                merge_target=merge_target,
                auto_merge=auto_merge,
                prompt=_prompt(
                    path=item.path,
                    key=key,
                    phase=phase,
                    workspace=workspace,
                    merge_target=merge_target,
                    tail=entry.prompt_tail,
                    execute_artifact=definition.artifacts["execute"].file,
                    mode=entry.mode,
                ),
            )
        )
        accepted_claims.extend(claims)

    for item, result in candidates:
        if item.path in live_paths:
            continue
        repo_refusal = repositories.refusals.get(item.path)
        if repo_refusal is not None:
            blocked.append(repo_refusal)
            continue
        finish = finish_plans.get(item.path)
        if finish is not None and finish.blockers:
            blocked.append(BlockedItem(item.path, "worktree-unprovable", "; ".join(finish.blockers)))
            continue
        targets = finish.targets if finish is not None else ()
        target_claims = tuple(
            Claim(WorktreeScope(path), "write", item.path) for target in targets for path in _finish_worktrees(target)
        )
        held = first_conflicts(target_claims, (*live_claims, *accepted_claims))
        if held:
            blocked.append(
                BlockedItem(
                    item.path,
                    "worktree-pending",
                    "a finish target is occupied by another worker: "
                    + "; ".join(sorted({f"{_scope_label(mine)} held by {theirs.owner}" for mine, theirs in held})),
                )
            )
            continue
        item_repo, context = evidence(item)
        if not has_evidence(item_repo, context):
            blocked.append(BlockedItem(item.path, "invalid", "repository evidence unavailable for this item"))
            continue
        # The stage decides which affects claims this candidate would hold.
        phase = _candidate_phase(item, result)
        # No context here means `ItemRepo.path` is None: such items share the `<legacy>` identity.
        identity = context.identity if context is not None else "<legacy>"
        identities = [identity]
        for target in targets:
            target_context = next(
                (c for c in repo_contexts.values() if str(target.repo.path) in c.checkout_usable_by_path), None
            )
            identities.append(target_context.identity if target_context else str(target.repo.path))
        # Empty affects claims each repository identity as a whole. Duplicate
        # identity and workspace claims collapse to one value. A design/plan
        # candidate holds none (`claims_for`).
        candidate_claims = tuple(
            dict.fromkeys(claim for ident in identities for claim in claims_for(item.path, phase, ident, item.affects))
        )
        if phase in CODE_WRITE_PHASES and any(
            owner != item.path and paths_overlap(member, held_member)
            for member in _uncertain_members(item.affects)
            for owner, held_member in uncertain_live
        ):
            blocked.append(
                BlockedItem(item.path, "worktree-unprovable", "live item's repository is unavailable for affects check")
            )
            continue
        held = first_conflicts(candidate_claims, (*live_claims, *accepted_claims))
        if held:
            blocked.append(
                BlockedItem(
                    path=item.path,
                    kind="affects-overlap",
                    reason=(
                        "affects overlap with a live or already-planned dispatch: "
                        + "; ".join(
                            sorted(
                                {
                                    f"{_scope_label(mine)} (held by {theirs.owner} as {_scope_label(theirs)})"
                                    for mine, theirs in held
                                }
                            )
                        )
                    ),
                )
            )
            continue
        # Missing live target evidence is an admission-evidence refusal, not
        # an alternative conflict predicate. Proven claims take precedence.
        if uncertain_finish_owners and phase not in READ_ONLY_PHASES:
            blocked.append(
                BlockedItem(
                    item.path,
                    "worktree-unprovable",
                    "live finish target occupancy is unavailable for: " + ", ".join(sorted(uncertain_finish_owners)),
                )
            )
            continue

        # Keyed on `mode`, not on the `finish` stage -- a workspace may set
        # any stage to `relay`, and mode is the property that means "no human
        # is in the room but a decision is needed".
        try:
            resolution = resolve(item, result)
        except DispatchProfileError as exc:
            blocked.append(
                BlockedItem(
                    path=item.path,
                    kind=exc.kind,
                    reason=(
                        f"dispatch rules for stage {cast(Dispatch, result.dispatch).stage!r}: {exc}; "
                        "check the shared/local dispatch file"
                    ),
                )
            )
            continue
        entry = resolution.profile

        # Capacity is per pool and keyed on the resolved mode. Refused
        # candidates never enter dispatches and consume no slot.
        if entry.mode == "attend":
            accepted_attend = sum(1 for dispatch in dispatches if dispatch.mode == "attend")
            if accepted_attend >= attend_slots_free:
                blocked.append(
                    BlockedItem(
                        path=item.path,
                        kind="capacity",
                        reason=(
                            f"ready, but no attend slot free "
                            f"({live_attend} live + {accepted_attend} planned of max_attend={max_attend})"
                        ),
                    )
                )
                continue
        elif sum(1 for dispatch in dispatches if dispatch.mode != "attend") >= slots_free:
            blocked.append(BlockedItem(path=item.path, kind="capacity", reason="ready, but no worker slot free"))
            continue

        # Placement is computed in the item's own repository, at every stage
        # -- a finish runs in the item's own worktree and merges from there.
        code_repo = code_repository(item, item_repo)
        chain = (
            compute_chain(item, by_path, code_repo, worktrees_dir=worktrees, default_base=base_of(context))
            if code_repo is not None
            else ()
        )
        placement = chain[-1] if chain else None
        # The engine refreshes every worktree in the chain at stage start, so
        # a chain worktree another worker holds -- an owner a sibling's finish
        # is merging into, above all -- must wait a cycle (D-010).
        chain_claims = {Claim(WorktreeScope(str(step.worktree)), "write", item.path): step for step in chain}
        held = first_conflicts(tuple(chain_claims), (*live_claims, *accepted_claims))
        if held:
            blocked.append(
                BlockedItem(
                    item.path,
                    "worktree-pending",
                    "a worktree in this item's placement chain is occupied by another worker: "
                    + "; ".join(
                        sorted(
                            {
                                f"{chain_claims[mine].path} ({_scope_label(mine)}) held by {theirs.owner}"
                                for mine, theirs in held
                            }
                        )
                    ),
                )
            )
            continue

        owner = enclosing_owner(item, by_path)
        if placement is not None:
            worktree = WorktreePlacement(str(placement.worktree), placement.branch, str(placement.parent_worktree))
        else:
            # No code placement (D-008): the workspace primary checkout, with no
            # worktree claim.
            worktree = WorktreePlacement(workspace, None, None)
        merge_target = _merge_target(placement, owner, base_of(context))
        auto_merge = _auto_merge(
            phase=phase,
            mode=entry.mode,
            supervise_merges=supervise_merges,
            owner=owner,
            path=item.path,
            root=root,
        )
        own_claims = (Claim(WorktreeScope(str(placement.worktree)), "write", item.path),) if placement else ()
        claims = tuple(dict.fromkeys((*candidate_claims, *target_claims, *own_claims)))
        _emit(
            item,
            phase,
            resolution,
            worktree,
            placement,
            merge_target,
            item_repo,
            label=_session_label(result, stale.get(item.path, ())),
            auto_merge=auto_merge,
            targets=targets,
            claims=claims,
        )

    override = repositories.override
    if override is not None:
        # The explicit override's accepted dispatches report the caller's
        # repository as given.
        dispatch_repos = {dispatch.key: override for dispatch in dispatches}

    return OrchestratePlan(
        path=root,
        terminal=False,
        max_parallel=max_parallel,
        supervise_merges=supervise_merges,
        live=tuple(live),
        slots_free=slots_free,
        dispatches=tuple(dispatches),
        advances=tuple(advances),
        blocked=tuple(blocked),
        warnings=tuple(warnings),
        dispatch_resolutions=MappingProxyType(resolutions),
        dispatch_repos=MappingProxyType(dispatch_repos),
        placements=MappingProxyType(placements),
        finish_targets=MappingProxyType(finish_targets),
        human_checkpoints=MappingProxyType(human_checkpoints),
        loadouts=MappingProxyType(loadouts),
        max_attend=max_attend,
        attend_slots_free=attend_slots_free,
        live_finishes=tuple(
            live_finish_of(key, by_session[key]) for key in live if _live_phase(by_session[key], key) == "finish"
        ),
    )


@dataclass(frozen=True, slots=True)
class OrchestrateResult:
    """The plan, the nearest owner's decisions, and every hold in the subtree.

    `holds` covers every item in the planned subtree, from any ledger, unlike
    the root-owner decision fields (`open_decisions` and `assumed_decisions`).

    `run_orchestrate` gathers one `Observation` through
    `gw_orchestrate.observation.observe()`, so routing, root-owner decisions and
    subtree holds answer from the same reading of each decision ledger, read
    once per run. That reading is not atomic across owners.

    `code_repo` is the resolved root code repository. `code_repo_name` and
    `code_repo_source` say *why* it was chosen -- `ItemRepo.name`/`.source`
    from `resolve_item_repo` -- and are both `None` for an explicit `repo=`,
    which bypasses that resolution entirely.
    """

    plan: OrchestratePlan
    decisions_owner_path: str | None = None
    decisions_ledger_path: str | None = None
    open_decisions: tuple[_decisions.Decision, ...] = ()
    assumed_decisions: tuple[_decisions.Decision, ...] = ()
    decision_counts: Mapping[str, int] = MappingProxyType({})
    warnings: tuple[str, ...] = ()
    holds: tuple[HoldReport, ...] = ()
    code_repo: str | None = None
    code_repo_name: str | None = None
    code_repo_source: str | None = None

    @property
    def path(self) -> str:
        return self.plan.path

    @property
    def terminal(self) -> bool:
        return self.plan.terminal

    @property
    def max_parallel(self) -> int:
        return self.plan.max_parallel

    @property
    def supervise_merges(self) -> bool:
        return self.plan.supervise_merges

    @property
    def slots_free(self) -> int:
        return self.plan.slots_free

    @property
    def max_attend(self) -> int:
        return self.plan.max_attend

    @property
    def attend_slots_free(self) -> int:
        return self.plan.attend_slots_free

    @property
    def live(self) -> tuple[str, ...]:
        return self.plan.live

    @property
    def live_finishes(self) -> tuple[LiveFinish, ...]:
        return self.plan.live_finishes

    @property
    def dispatches(self) -> tuple[PlannedDispatch, ...]:
        return self.plan.dispatches

    @property
    def dispatch_resolutions(self) -> Mapping[str, DispatchResolution]:
        return self.plan.dispatch_resolutions

    @property
    def dispatch_repos(self) -> Mapping[str, ItemRepo]:
        return self.plan.dispatch_repos

    @property
    def finish_targets(self) -> Mapping[str, tuple[FinishTarget, ...]]:
        return self.plan.finish_targets

    @property
    def human_checkpoints(self) -> Mapping[str, HumanCheckpoints]:
        return self.plan.human_checkpoints

    @property
    def placements(self) -> Mapping[str, Placement]:
        return self.plan.placements

    @property
    def loadouts(self) -> Mapping[str, LoadoutDispatch]:
        return self.plan.loadouts

    @property
    def advances(self) -> tuple[PlannedAdvance, ...]:
        return self.plan.advances

    @property
    def blocked(self) -> tuple[BlockedItem, ...]:
        return self.plan.blocked


@dataclass(frozen=True, slots=True)
class _Decisions:
    """The nearest decision owner's ledger, resolved. A type rather than a six-tuple: six
    same-shaped positional returns at a call site is a transposition waiting to
    happen, which is the reason `ResultsFacts` is a type too."""

    owner_path: str | None = None
    ledger_path: str | None = None
    open_: tuple[_decisions.Decision, ...] = ()
    assumed: tuple[_decisions.Decision, ...] = ()
    counts: Mapping[str, int] = MappingProxyType({})
    warnings: tuple[str, ...] = ()


def _resolve_decisions(reading: LedgerReading, path: str) -> _Decisions:
    """The decision owner's open and assumed decisions.

    Empty throughout when *path* is unknown -- a shape rather than an error.
    Release, Epic, and Feature items own their own ledgers, while a lone leaf
    owns itself.
    """
    ledger = reading.for_path(path)
    if ledger is None:
        return _Decisions()
    return _Decisions(
        owner_path=ledger.owner,
        ledger_path=str(ledger.path),
        open_=tuple(_decisions.query(ledger.entries, status="open")),
        assumed=tuple(_decisions.query(ledger.entries, status="assumed")),
        counts=MappingProxyType(_decisions.counts(ledger.entries)),
        warnings=ledger.warnings,
    )


def _subtree_ledger_warnings(reading: LedgerReading, path: str, subtree: Iterable[str]) -> tuple[str, ...]:
    """Parse warnings of the subtree's other decision owners, each naming its owner.

    *path*'s own owner is `_resolve_decisions`' to report, bare.
    """
    owners = {reading.owner_of[member] for member in subtree if member in reading.owner_of}
    owners.discard(reading.owner_of.get(path, ""))
    return tuple(
        f"decision ledger {owner}: {warning}" for owner in sorted(owners) for warning in reading.ledgers[owner].warnings
    )


def run_orchestrate(
    layout: WorkspaceLayout,
    path: str,
    *,
    live: tuple[str, ...] = (),
    repo: Path | None = None,
    repo_name: str | None = None,
) -> OrchestrateResult:
    """Compute the dispatch plan for *path*'s subtree. Read-only throughout.

    Never mutates a work item, a worktree or the manifest.

    `repo` defaults to the root item's resolved repository
    (`resolve_item_repo(layout, root_item, by_path, repo_name=repo_name)`),
    not the layout's `repo_root`. An explicit `repo` still wins and **skips
    that resolution entirely**: an argument is not a default. Every item
    then belongs to that one repository, named by the directory's basename
    for placement (D-009). `repo_name` selects among several declared
    repositories and is ignored when `repo` is given. Descendants use
    independently observed repository contexts; an undeclared `repo:` blocks
    only that descendant. Placement is computed under the layout's worktrees
    directory; nothing here lists worktrees or inspects a checkout for it.
    """
    # `observation` builds on this module's types, so the import waits for the call.
    from gw_orchestrate.observation import observe

    observation = observe(layout, path, live=live, repo=repo, repo_name=repo_name)
    items = observation.items
    repositories = observation.repositories
    computed = plan(observation)

    decisions = _resolve_decisions(observation.ledgers, path)
    subtree = {path, *(item.path for item in _descendants(items, path))}
    ledger_warnings = decisions.warnings + _subtree_ledger_warnings(observation.ledgers, path, subtree)
    return OrchestrateResult(
        plan=computed,
        decisions_owner_path=decisions.owner_path,
        decisions_ledger_path=decisions.ledger_path,
        open_decisions=decisions.open_,
        assumed_decisions=decisions.assumed,
        decision_counts=decisions.counts,
        warnings=computed.warnings + ledger_warnings + repositories.notes,
        holds=open_holds_in(observation.ledgers, subtree),
        code_repo=repositories.code_repo,
        code_repo_name=repositories.code_repo_name,
        code_repo_source=repositories.code_repo_source,
    )


__all__ = [
    "BLOCKED_KINDS",
    "BLOCKER_KIND_TO_BLOCKED",
    "DISPATCH_COMMAND",
    "DISPATCH_PHASES",
    "NO_SUB_DISPATCH_LINE",
    "WORKER_PLACEMENT_LINE",
    "WORKSPACE_VAR",
    "BlockedItem",
    "HoldReport",
    "HumanCheckpoints",
    "LiveFinish",
    "OrchestratePlan",
    "OrchestrateResult",
    "PlannedAdvance",
    "plan",
    "read_human_checkpoints",
    "run_orchestrate",
]
