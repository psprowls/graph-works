"""Archiving a terminal item or wiki page, and the pointer that has to go
with it.

`work_tracker_okf.archive` owns the work-item move -- `plan_archive` /
`apply_archive` -- and `doc_wiki_okf.archive` owns the wiki-page move, under
the same two names, aliased on import so one module can hold both. Neither
package is `WorkspaceLayout`-shaped, so neither can call upward into a
function like `provenance.clear_active_work` -- this module is the
composition, same as it always was for the pointer clear.

Clearing the pointer is *behaviour*, so it belongs here rather than in the CLI
that will route to this function: the gw-cli design rule is a thin
Typer CLI with all logic in core.

Both plans are computed against one bundle snapshot, but applying them is a
second hazard beyond either plan's own `ok`: `okf_ext.moves.apply` never
updates the in-memory `Bundle` (its own docstring: "the caller reloads"), so
applying the two plans sequentially against that same stale snapshot is unsafe
whenever one lane's referrer rewrite target is also the other lane's move
source -- the second apply would move that member using its pre-rewrite
content, silently discarding the first apply's already-written correction.
`_touched_members` and the pre-apply conflict check in `run_archive` are the
guard against that.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from doc_wiki_okf.archive import ARCHIVE_IGNORE as WIKI_ARCHIVE_IGNORE
from doc_wiki_okf.archive import ArchivePlan as WikiArchivePlan
from doc_wiki_okf.archive import ArchiveResult as WikiArchiveResult
from doc_wiki_okf.archive import apply_archive as apply_wiki_archive
from doc_wiki_okf.archive import plan_archive as plan_wiki_archive
from doc_wiki_okf.archive import wiki_lanes
from doc_wiki_okf.resources import seeded_schema_set
from doc_wiki_okf.sources import SOURCE_TYPE, entry_keys_from
from gw_kernel.workspace import provenance
from gw_kernel.workspace.bundle import load_workspace_bundle
from gw_kernel.workspace.bundle_lock import commit_pending
from gw_kernel.workspace.commits import COMMIT_FAILED_PREFIX, CommitOutcome, WorkspaceCommit, item_stem
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.repos import resolve_repos
from gw_pipeline.place import PruneKept, PruneReport
from gw_pipeline.placement import NullNotifier
from gw_pipeline.transactions import MutationApplication, apply_mutation
from okf_ext.bundle import SCHEMA_DIRNAME
from okf_ext.moves import MovePlan, stranded_warning
from okf_ext.schemas import SchemaSet, load_schemas
from okf_io import Bundle, append_log_entry, load
from okf_io import parse as parse_document
from work_tracker_okf.archive import plan_archive
from work_tracker_okf.items import ARCHIVE_IGNORE, load_items
from work_tracker_okf.mutation import PlannedWrite, WorkMutationPlan

from gw_work.place import run_place


def _touched_members(plan: MovePlan) -> frozenset[str]:
    """Every member a plan will move or rewrite the body/frontmatter of.

    Applying two independently-planned `MovePlan`s sequentially against the
    same in-memory bundle is unsafe when one plan's referrer rewrite target is
    also the other plan's move source: `okf_ext.moves.apply` never updates the
    in-memory `Bundle` (its own docstring: "the caller reloads"), so the
    second apply would move that member using its pre-rewrite content,
    silently discarding the first apply's already-written correction. This is
    the set the two lanes' plans are checked for overlap against before
    either is allowed to apply.
    """
    return frozenset({move.source for move in plan.moves} | {edit.member for edit in plan.edits})


def _wiki_schema_set(layout: WorkspaceLayout) -> SchemaSet:
    """The schema set this workspace declares.

    The workspace's own `.gw/schema/` when it has one, so archiving follows the
    layout actually on disk rather than the installed package's assumption --
    a workspace that has not yet run `gw config sync` still archives correctly.
    Gated on the directory existing, the same way `lint_drift.lanes._wiki_rules`
    gates its `schema_rule`; without one, the package's own seeded schemas are
    the fallback, which is precisely the behavior the deleted `WIKI_LANES`
    constant had.
    """
    schema_dir = layout.config_dir / SCHEMA_DIRNAME
    return load_schemas(schema_dir) if schema_dir.is_dir() else seeded_schema_set()


@dataclass(frozen=True, slots=True)
class ArchiveRun:
    """What one archive did, work-item half and wiki half. `result`/`wiki` are
    `None` for a dry run, a refused plan, or a cross-lane conflict -- the
    three cases where nothing was applied, so there is nothing to report but
    the plans themselves."""

    plan: WorkMutationPlan
    wiki_plan: WikiArchivePlan
    conflict: tuple[str, ...] = ()
    result: MutationApplication | None = None
    wiki: WikiArchiveResult | None = None
    pointer_cleared: bool = False
    logged: str | None = None
    wiki_commit: CommitOutcome | None = None
    pruned: PruneReport | None = None
    prune_warnings: tuple[str, ...] = ()
    #: Wiki tokens a sweep held back to the next sweep because their plan
    #: touched a Source whose `source_path` this archive rebases.
    deferred: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """False when either half's plan carries a refusal, or the two halves
        would corrupt each other's referrer rewrites if both applied against
        the same stale bundle snapshot. All-or-nothing across both lanes: a
        refusal -- or a conflict -- on one side blocks the other's apply too,
        extending the existing "a sweep fails closed" invariant."""
        return self.plan.ok and self.wiki_plan.ok and not self.conflict


def stranded_warnings(run: ArchiveRun) -> tuple[str, ...]:
    """Project lane-labelled wikilink diagnostics and wiki commit failures."""
    work_entries = () if run.plan.move_plan is None else run.plan.move_plan.stranded
    warnings: list[str] = []
    for label, entries in (("work items", work_entries), ("wiki pages", run.wiki_plan.moves.stranded)):
        warning = stranded_warning(entries)
        if warning is not None:
            warnings.append(f"{label}: {warning}")
    # `getattr`: interface tests hand this duck-typed runs that predate `deferred`.
    warnings.extend(
        f"wiki {token}: deferred to the next sweep; it touches a Source whose source_path this archive rebases"
        for token in getattr(run, "deferred", ())
    )
    if run.wiki_commit is not None and run.wiki_commit.status == "failed":
        warnings.append(f"{COMMIT_FAILED_PREFIX}{run.wiki_commit.reason}")
    return tuple(warnings)


def _prune_roots(
    layout: WorkspaceLayout, roots: Sequence[str], *, today: date, dry_run: bool
) -> tuple[PruneReport | None, tuple[str, ...]]:
    """Prune each archived root's worktrees and merged branches, folding the
    per-root reports into one. A refusal or exception is a warning line: the
    archive has already succeeded (or, dry run, is only being previewed)."""
    if not roots:
        return None, ()
    removed: list[str] = []
    deleted: list[str] = []
    kept: list[PruneKept] = []
    warnings: list[str] = []
    for root in roots:
        try:
            result = run_place(
                layout,
                root,
                mode="prune",
                dry_run=dry_run,
                repo_name=None,
                today=today,
                notifier=NullNotifier(),
            )
        except Exception as exc:
            warnings.append(f"prune {root}: {type(exc).__name__}: {exc}")
            continue
        if result.refusal is not None:
            warnings.append(f"prune {root}: {result.refusal.kind}: {result.refusal.detail}")
        if result.pruned is not None:
            removed.extend(result.pruned.removed_worktrees)
            deleted.extend(result.pruned.deleted_branches)
            kept.extend(result.pruned.kept)
    return PruneReport(tuple(removed), tuple(deleted), tuple(kept)), tuple(warnings)


def _plan_with_log_entry(plan: WorkMutationPlan, bundle_root: Path, today: date, logged: str) -> WorkMutationPlan:
    """Fold the archive's `log.md` entry into *plan*, chaining onto any
    existing `log.md` write (from reference repair) instead of layering a
    second, independently-sourced write onto the same member -- see
    `work/bug-archive-duplicate-log-write` for why that trips the transaction
    layer's duplicate-target guard."""
    existing = next((write for write in plan.writes if write.member == "log.md"), None)
    base = (
        parse_document(existing.after.decode("utf-8"), path=bundle_root / "log.md")
        if existing is not None
        else load(bundle_root / "log.md")
    )
    log = append_log_entry(base, logged, on=today, dry_run=True)
    before_digest = (
        existing.before_digest if existing is not None else hashlib.sha256(log.before.encode("utf-8")).hexdigest()
    )
    source_member = existing.source_member if existing is not None else None
    merged = PlannedWrite("log.md", before_digest, log.after.encode("utf-8"), source_member)
    others = tuple(write for write in plan.writes if write.member != "log.md")
    return replace(plan, writes=tuple(sorted((*others, merged), key=lambda write: write.member)))


def _archived_member(path_mapping: Mapping[str, str], member: str) -> str | None:
    """Where *member* lands under *path_mapping* (extensionless item ids):
    an item's own page `<id>.md`, or anything beneath its sibling directory
    `<id>/`. `None` when the archive does not move it."""
    for source, dest in path_mapping.items():
        if member == f"{source}.md":
            return f"{dest}.md"
        if member.startswith(f"{source}/"):
            return f"{dest}/{member[len(source) + 1 :]}"
    return None


def _source_rebases(plan: WorkMutationPlan, bundle: Bundle) -> dict[str, str]:
    """The new `source_path` for every Source page that points at a member
    this archive moves (`path_mapping`: an item's page or anything under its
    directory), keyed by the Source's member path.

    Every Source kind is rebased, not only `work-item`: whatever names a
    member the work archive moves would otherwise dangle. A `work-item`
    Source names its item's page in place (`work/x.md`), and `okf_ext.moves`
    rebases only `resource`-shaped keys, so without this the archived item
    would leave the Source with a `schemas.unresolved-member`. A leading `/`
    is matched through and kept on the rewritten value. A Source the work
    archive itself moves is left alone. Reads only.
    """
    rebases: dict[str, str] = {}
    if not plan.path_mapping:
        return rebases
    for concept_id in bundle.by_type(SOURCE_TYPE):
        member = f"{concept_id}.md"
        if _archived_member(plan.path_mapping, member) is not None:
            continue
        value = bundle.concepts[concept_id].fm_data().get("source_path")
        if not isinstance(value, str):
            continue
        slash = "/" if value.startswith("/") else ""
        dest = _archived_member(plan.path_mapping, value[len(slash) :])
        if dest is not None:
            rebases[member] = f"{slash}{dest}"
    return rebases


def _plan_with_source_rebase(plan: WorkMutationPlan, bundle: Bundle, rebases: Mapping[str, str]) -> WorkMutationPlan:
    """Fold each of *rebases* (`_source_rebases`) into *plan* as a
    `PlannedWrite`, chaining onto any write reference repair already planned
    for the same page, so the preview shows it, apply performs it, and the
    cross-lane overlap guard sees the page as a work-touched member.

    Always edits a fresh parse, never `bundle.concepts[...]` itself: the same
    bundle snapshot goes on to plan and apply the wiki half.
    """
    if not rebases:
        return plan
    existing = {write.member: write for write in plan.writes}
    rebased: dict[str, PlannedWrite] = {}
    for member, value in rebases.items():
        prior = existing.get(member)
        original = bundle.concepts[member[:-3]].serialize()
        document = parse_document(
            prior.after.decode("utf-8") if prior is not None else original, path=bundle.root / member
        )
        document.set("source_path", value)
        before_digest = (
            prior.before_digest if prior is not None else hashlib.sha256(original.encode("utf-8")).hexdigest()
        )
        source_member = prior.source_member if prior is not None else None
        rebased[member] = PlannedWrite(member, before_digest, document.serialize().encode("utf-8"), source_member)
    others = tuple(write for write in plan.writes if write.member not in rebased)
    return replace(plan, writes=tuple(sorted((*others, *rebased.values()), key=lambda write: write.member)))


def _defer_rebased_sources(
    wiki_plan: WikiArchivePlan,
    rebased: Set[str],
    replan: Callable[[tuple[str, ...]], WikiArchivePlan],
) -> tuple[WikiArchivePlan, tuple[str, ...]]:
    """Drop from a sweep's *wiki_plan* every token whose own plan touches a
    member of *rebased*, re-planning until the two are disjoint.

    A token that moves a rebased Source, or rewrites a link inside one (a
    proposal or Source the rebased page links to), is held back. Each token's
    plan is computed alone only when the combined plan overlaps, so the common
    sweep pays nothing; if no single token explains a combined overlap, every
    remaining token is held back, so the loop always terminates disjoint.
    Returns the final plan and the deferred tokens, sorted.
    """
    deferred: set[str] = set()
    while wiki_plan.tokens and _touched_members(wiki_plan.moves) & rebased:
        # The all-tokens fallback is defensive: it only fires if no single token explains the overlap.
        offending = {token for token in wiki_plan.tokens if _touched_members(replan((token,)).moves) & rebased} or set(
            wiki_plan.tokens
        )
        deferred |= offending
        wiki_plan = replan(tuple(token for token in wiki_plan.tokens if token not in offending))
    return wiki_plan, tuple(sorted(deferred))


def run_archive(
    layout: WorkspaceLayout,
    paths: Sequence[str] | str | None = None,
    wiki_slugs: Sequence[str] | None = (),
    *,
    today: date,
    dry_run: bool = True,
    before_apply: Callable[[ArchiveRun], None] | None = None,
) -> ArchiveRun:
    """Archive canonical work-item *paths*, or every eligible item when `None`.
    *wiki_slugs* (path-qualified wiki page tokens, e.g. `"adrs/2026-08-12-foo"`),
    or every eligible proposal and drained Source when `None`.

    `wiki_slugs` defaults to `()` -- zero wiki involvement -- so every caller
    that predates the wiki half is unaffected.

    The bundle is loaded through the **union** of both packages' wide lenses,
    never either package's narrow one: each side's `moves` call needs its own
    per-item or per-page artifacts visible to plan correctly.

    Both plans are computed before either applies. If either is not `ok`,
    **neither side applies** -- extending the existing "a sweep fails closed"
    invariant across both lanes rather than silently archiving one half while
    the other refuses.

    A third refusal sits alongside those two: if the two plans' touched
    members overlap -- one lane's referrer rewrite target is also the other
    lane's move source -- applying both against the same stale bundle
    snapshot would have the second apply move that member using its
    pre-rewrite content, silently discarding the first apply's correction.
    `_touched_members` computes that overlap and, when non-empty, neither
    side applies, same as a plan refusal.

    The pointer is cleared from `result.archived` -- what actually moved on
    the work-item side -- not from *slugs*, and never from the wiki side: a
    wiki page carries no active-work pointer.
    The pointer is cleared only when at least one work root archived.

    When the wiki plan rewrites a link in `log.md`, the archive entry is
    appended after the wiki apply rather than folded into the work transaction,
    because the rewrite is planned against the pre-archive snapshot.
    Wiki writes remain outside the work mutation transaction; their own
    commit follows the wiki apply and any deferred log append.

    `dry_run=True` by default, matching every writer in this workspace.

    `before_apply`, when supplied on a live call, inspects the actual candidate
    with application fields empty before any domain write. Raising aborts the
    call; exceptions propagate. The callback must not mutate the candidate or
    workspace. Dry runs never invoke it. Omitting it preserves CLI behavior.

    No clock. `today=` is required, the way every writer in this workspace
    takes it.
    """
    bundle = load_workspace_bundle(layout, ignore=(*ARCHIVE_IGNORE, *WIKI_ARCHIVE_IGNORE))
    plan = plan_archive(bundle, load_items(bundle), paths)
    schema_set = _wiki_schema_set(layout)
    lanes = wiki_lanes(schema_set)
    wiki_plan = plan_wiki_archive(bundle, wiki_slugs, lanes=lanes, entry_keys=entry_keys_from(schema_set))
    # A Source whose `source_path` the work half rebases cannot also be moved or
    # edited by the wiki half this run: the two plans would overlap on it. A
    # sweep defers every wiki token whose plan touches such a Source to the
    # next sweep (reported in `deferred`), by which point the rebased
    # `source_path` already names the archived item. Targeted wiki tokens are
    # never dropped: an unavoidable overlap stays a visible `conflict` refusal,
    # never a silently skipped rebase.
    rebases = _source_rebases(plan, bundle)
    deferred: tuple[str, ...] = ()
    if wiki_slugs is None and rebases:
        wiki_plan, deferred = _defer_rebased_sources(
            wiki_plan,
            rebases.keys(),
            lambda tokens: plan_wiki_archive(bundle, tokens, lanes=lanes, entry_keys=entry_keys_from(schema_set)),
        )
    plan = _plan_with_source_rebase(plan, bundle, rebases)
    work_touched = {
        *(move.source for move in plan.moves),
        *(move.dest for move in plan.moves),
        *(write.member for write in plan.writes),
        *plan.deletes,
    }
    conflict = tuple(sorted(work_touched & _touched_members(wiki_plan.moves)))

    work_roots = tuple(
        source
        for source in plan.path_mapping
        if not any(source.startswith(f"{other}/children/") for other in plan.path_mapping if other != source)
    )
    messages = [f"archived {', '.join(work_roots)}"] if work_roots else []
    if wiki_plan.tokens:
        messages.append(f"archived wiki {', '.join(wiki_plan.tokens)}")
    logged = "; ".join(messages) or None
    # The wiki half's referrer rewrite of log.md is planned against the
    # pre-archive snapshot; folding the entry into the work transaction first
    # would have that rewrite silently erase it. Defer the append past the
    # wiki apply instead, against the freshly written file.
    defer_log = logged is not None and any(edit.member == "log.md" for edit in wiki_plan.moves.edits)
    if logged is not None and not defer_log:
        plan = _plan_with_log_entry(plan, bundle.root, today, logged)
    candidate = ArchiveRun(plan=plan, wiki_plan=wiki_plan, conflict=conflict, logged=logged, deferred=deferred)
    if plan.ok and wiki_plan.ok and not conflict and (dry_run or before_apply is not None):
        # Nothing has moved yet, so the preview prunes the items where they are. The
        # candidate handed to `before_apply` carries it too, so an applier's re-plan
        # projects the same plan the dry run showed.
        pruned, prune_warnings = _prune_roots(layout, work_roots, today=today, dry_run=True)
        candidate = replace(candidate, pruned=pruned, prune_warnings=prune_warnings)
    if not dry_run and before_apply is not None:
        before_apply(candidate)
    if dry_run or not plan.ok or not wiki_plan.ok or conflict:
        return candidate

    # `bundle` (line 166) was loaded with a wider ignore set than IGNORE
    # (ARCHIVE_IGNORE + WIKI_ARCHIVE_IGNORE) -- not eligible as baseline_bundle.
    work_subject = (
        f"workspace: archive {item_stem(work_roots[0])}"
        if len(work_roots) == 1
        else f"workspace: archive {len(work_roots)} items"
    )
    result = apply_mutation(layout, plan, repo_roots=resolve_repos(layout), commit=WorkspaceCommit(work_subject))
    if not result.ok:
        return ArchiveRun(plan=plan, wiki_plan=wiki_plan, result=result, logged=logged, deferred=deferred)

    # The work journal is complete before wiki mutation begins. A wiki preflight
    # refusal above therefore blocks both sides; a failed work transaction never
    # reaches this call.
    wiki_result = apply_wiki_archive(bundle, wiki_plan)
    if defer_log:
        assert logged is not None  # narrowed by defer_log
        append_log_entry(load(bundle.root / "log.md"), logged, on=today, dry_run=False)
    # Wiki writes use doc-wiki-okf's apply path, outside the work transaction.
    # Commit only their moved/edited members, changed indexes, and deferred log append.
    wiki_commit = None
    if wiki_plan.tokens:
        wiki_paths = tuple(
            sorted(
                _touched_members(wiki_plan.moves)
                | {move.dest for move in wiki_plan.moves.moves}
                | {update.path for update in wiki_result.indexes if update.changed}
                | ({"log.md"} if defer_log else set())
            )
        )
        wiki_subject = (
            f"workspace: archive wiki {wiki_plan.tokens[0]}"
            if len(wiki_plan.tokens) == 1
            else f"workspace: archive {len(wiki_plan.tokens)} wiki pages"
        )
        wiki_commit = commit_pending(layout, WorkspaceCommit(wiki_subject, extra_paths=wiki_paths))
    # An empty set still deletes an *invalid* legacy pointer inside
    # clear_active_work; a wiki-only archive must not have that side effect.
    cleared = provenance.clear_active_work(layout, set(work_roots)) if work_roots else False

    pruned, prune_warnings = _prune_roots(
        layout, tuple(plan.path_mapping[root] for root in work_roots), today=today, dry_run=False
    )
    return ArchiveRun(
        plan=plan,
        wiki_plan=wiki_plan,
        result=result,
        wiki=wiki_result,
        pointer_cleared=cleared,
        logged=logged,
        wiki_commit=wiki_commit,
        pruned=pruned,
        prune_warnings=prune_warnings,
        deferred=deferred,
    )


__all__ = ["ArchiveRun", "run_archive", "stranded_warnings"]
