"""The one owner of a work mutation: plan, apply, and retry a lost race.

There are two doors. `mutate` takes a planner and may plan again, so it retries
both a snapshot race and a clean stale-inventory rollback. `apply_proposal`
takes one fixed proposal, so it retries only the snapshot race: re-applying the
same plan cannot fix a stale inventory. Every other outcome comes back
unchanged after one attempt.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from gw_kernel.workspace.bundle import load_workspace_bundle
from gw_kernel.workspace.commits import WorkspaceCommit
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.repos import resolve_repos
from okf_io import Bundle, Document
from work_tracker_okf.items import IGNORE
from work_tracker_okf.mutation import WorkMutationPlan
from work_tracker_okf.retry import LOST_RACE, LostRacePolicy, bounded_retry

from gw_pipeline.transactions import MutationApplication, apply_mutation, only_stale_inventory


@dataclass(frozen=True, slots=True)
class Proposal:
    """One plan and everything the engine needs to apply it.

    The fields are `apply_mutation`'s keywords. *commit* has no default: every
    writer says whether it commits. *baseline* must be a load under
    `work_tracker_okf.items.IGNORE`, or an IGNORE reclassification of one.
    *repo_roots* of `None` means every declared repository.
    """

    plan: WorkMutationPlan
    commit: WorkspaceCommit | None = field(kw_only=True)
    baseline: Bundle | None = None
    repo_root: Path | None = None
    repo_roots: tuple[Path, ...] | None = None
    validate_read_set: Callable[[], None] | None = None
    parse_reuse: Mapping[str, Document] | None = None
    allowed_new_findings: tuple[tuple[str, str], ...] = ()
    lock_timeout: float | None = None


@dataclass(frozen=True, slots=True)
class Planned[R]:
    """What a planner answers: its result, and what to apply, if anything."""

    result: R
    proposal: Proposal | None


@dataclass(frozen=True, slots=True)
class Mutated[R]:
    """The last round's result, its application, and how many rounds ran."""

    result: R
    application: MutationApplication | None
    attempts: int


class Round:
    """One planning attempt, with a bundle loaded only if the planner reads it."""

    def __init__(self, layout: WorkspaceLayout, attempt: int) -> None:
        self._layout = layout
        self.attempt = attempt

    @cached_property
    def bundle(self) -> Bundle:
        return load_workspace_bundle(self._layout, ignore=IGNORE)

    @property
    def loaded(self) -> bool:
        """Whether `bundle` has been read; the owner reuses it as the baseline."""
        return "bundle" in self.__dict__


def lost_race(application: MutationApplication, *, replannable: bool) -> bool:
    """Whether *application* lost a race before leaving any effect behind."""
    return application.snapshot_retryable or (replannable and only_stale_inventory(application))


def _engine(layout: WorkspaceLayout, proposal: Proposal, baseline: Bundle | None) -> MutationApplication:
    return apply_mutation(
        layout,
        proposal.plan,
        commit=proposal.commit,
        lock_timeout=proposal.lock_timeout,
        repo_root=proposal.repo_root,
        repo_roots=resolve_repos(layout) if proposal.repo_roots is None else proposal.repo_roots,
        baseline_bundle=baseline,
        parse_reuse=proposal.parse_reuse,
        allowed_new_findings=proposal.allowed_new_findings,
        validate_read_set=proposal.validate_read_set,
    )


def mutate[R](
    layout: WorkspaceLayout,
    planner: Callable[[Round], Planned[R]],
    *,
    apply: bool,
    policy: LostRacePolicy = LOST_RACE,
) -> Mutated[R]:
    """Plan, and when *apply* is set, apply; plan again after a lost race.

    Each attempt calls *planner* with a fresh `Round`. With *apply* false, or
    no proposal, it plans once and writes nothing.
    """

    def attempt(index: int) -> Mutated[R]:
        current = Round(layout, index)
        planned = planner(current)
        proposal = planned.proposal
        if not apply or proposal is None:
            return Mutated(planned.result, None, index + 1)
        baseline = proposal.baseline
        if baseline is None and current.loaded:
            baseline = current.bundle
        return Mutated(planned.result, _engine(layout, proposal, baseline), index + 1)

    def retryable(outcome: Mutated[R]) -> bool:
        return outcome.application is not None and lost_race(outcome.application, replannable=True)

    return bounded_retry(attempt, retryable, policy)


def apply_proposal(
    layout: WorkspaceLayout, proposal: Proposal, *, policy: LostRacePolicy = LOST_RACE
) -> MutationApplication:
    """Apply one fixed *proposal*, again only if its snapshot was raced.

    The same-plan retry succeeds only if the plan's preimages are true again;
    otherwise the next attempt refuses with "changed since planning", and the
    proposal's baseline is reused across attempts. A writer that must survive a
    real concurrent change needs `mutate`.
    """
    return bounded_retry(
        lambda _: _engine(layout, proposal, proposal.baseline),
        lambda application: lost_race(application, replannable=False),
        policy,
    )
