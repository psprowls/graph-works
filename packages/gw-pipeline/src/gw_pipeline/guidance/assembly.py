"""Deterministic guidance assembly for `gw work next` (epic decision 8).

Two streams, claims then answered ledger decisions. Claims are selected at
plan and execute only: the three that best match the item's text
(`guidance.selection`). Every ledger decision is delivered. Nothing here raises
for a content reason, and every read failure is a warning on the returned
`Guidance`. The one exception is the tokenizer:
`count_tokens` may fetch its encoding over the network, and a failure there
propagates as `TokenizerUnavailable` (a `ValueError`) so no stream mislabels
it as its own read failure; `run_next` turns it into a warning.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from gw_kernel.guidance.claims import read_claims, refresh_claims
from gw_kernel.guidance.closure import affects_overlap
from gw_kernel.guidance.commands import _item_repo
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.repos import declared_repositories
from okf_io import Bundle, Document
from tokens_io import count_tokens
from work_tracker_okf import decisions as _decisions
from work_tracker_okf.affects import code_affects
from work_tracker_okf.decisions import ledger_ref, prose_block
from work_tracker_okf.hierarchy import declared_repo
from work_tracker_okf.items import WorkItem, item_index
from work_tracker_okf.pipeline import EXECUTE
from work_tracker_okf.vocabulary import TERMINAL_STATUSES

from gw_pipeline.guidance.render import (
    Candidate,
    GuidanceEntry,
    claim_block,
    ledger_block,
    page_heading,
    render_guidance,
)
from gw_pipeline.guidance.selection import SELECTING_STAGES, TEXT_MATCH, Selection, select, stage_query
from gw_pipeline.members import confined_member

__all__ = [
    "EPIC_TYPES",
    "MISSING_ANSWER_WARNING",
    "NO_REPO_WARNING",
    "NO_TEXT_WARNING",
    "SKIPPED_CLAIMS_WARNING",
    "Guidance",
    "GuidanceEntry",
    "TokenizerUnavailable",
    "affects_overlap",
    "assemble_guidance",
    "build_guidance",
    "covered_epic",
    "ledger_candidates",
    "selected_candidates",
    "write_guidance",
]

MISSING_ANSWER_WARNING: Final = "answered ledger entries with no **Answer:** paragraph, skipped: {count}"
SKIPPED_CLAIMS_WARNING: Final = (
    "malformed claim entries skipped by the claims index: {count} (see `gw wiki claims refresh`)"
)
NO_REPO_WARNING: Final = "no repository resolved for the item; no claims selected"
NO_TEXT_WARNING: Final = "no claims selected: there was no text to match"
#: A repository file path named in backticks in a plan document.
_PLAN_PATH: Final = re.compile(r"`([\w./\-]+/[\w.\-]+\.\w+)")


class TokenizerUnavailable(ValueError):
    """`count_tokens` failed -- e.g. `o200k_base` is uncached and the download
    raised. Deliberately not an `OSError`, so the streams' read-failure
    handlers let it through instead of reporting it as their own."""


def _tokens(text: str) -> int:
    try:
        return count_tokens(text)
    except (OSError, ValueError) as exc:
        raise TokenizerUnavailable(f"token counting failed: {exc}") from exc


@dataclass(frozen=True, slots=True)
class Guidance:
    phase: str
    entries: tuple[GuidanceEntry, ...]  # in assembly order
    warnings: tuple[str, ...]
    rendered: str  # the file body; "" when entries is empty
    tokens: int  # count_tokens(rendered)
    selection: Selection | None = None  # None when the stage selects nothing or selection was skipped


def build_guidance(
    candidates: Sequence[Candidate],
    *,
    phase: str,
    item_path: str,
    warnings: Sequence[str] = (),
    selection: Selection | None = None,
) -> Guidance:
    rendered = render_guidance(phase, item_path, candidates)
    return Guidance(
        phase=phase,
        entries=tuple(candidate.entry for candidate in candidates),
        warnings=tuple(warnings),
        rendered=rendered,
        tokens=_tokens(rendered) if rendered else 0,
        selection=selection,
    )


def write_guidance(guidance: Guidance, target: Path) -> Path | None:
    """Write *guidance* to *target*; `None`, writing nothing, when it has no entry.
    Propagates `OSError`: the caller turns it into a warning."""
    if not guidance.entries:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(guidance.rendered, encoding="utf-8", newline="\n")
    return target


def _member_link(concept_id: str) -> str:
    return f"/{concept_id}.md"


def _title(document: Document | None, fallback: str) -> str:
    title = None if document is None else document.fm.title
    return title if isinstance(title, str) and title.strip() else fallback


def selected_candidates(selection: Selection) -> list[Candidate]:
    """The admitted claims of *selection*, in rank order."""
    candidates: list[Candidate] = []
    for chosen in selection.admitted:
        row = chosen.row
        path = _member_link(row.page)
        text = claim_block(row.id, row.claim, row.constrains)
        entry = GuidanceEntry(row.kind, path, row.id, TEXT_MATCH, text, _tokens(text))
        candidates.append(Candidate("claims", page_heading(chosen.title, path), entry))
    return candidates


EPIC_TYPES: Final = frozenset({"Epic", "Release"})


def covered_epic(items: Sequence[WorkItem], item: WorkItem) -> WorkItem | None:
    """The nearest ancestor of *item* typed Epic or Release, or None.

    This is the epic whose answered decisions the `epic_brief` carried-context
    slot (`gw_work.epic_brief`) carries inline, so its ledger is skipped. It lives here,
    not in the brief's module, because `guidance` sits below `work` in the layer contract.
    `ancestor_paths` is root-first.
    """
    index = {other.path: other for other in items}
    for path in reversed(item.ancestor_paths):
        ancestor = index.get(path)
        if ancestor is not None and ancestor.type in EPIC_TYPES:
            return ancestor
    return None


def ledger_candidates(
    bundle_root: Path, items: Sequence[WorkItem], item: WorkItem, *, fallback_repo: str | None = None
) -> tuple[list[Candidate], tuple[str, ...]]:
    """Answered entries, Answer paragraph only, from the leaf's own ledger,
    its ancestors' (nearest first), then non-archived, non-terminal items in the
    same repository whose `affects` overlap the leaf's, sorted by path.

    "Same repository" compares resolved repos -- the nearest `repo:` over each
    item's ancestor chain (`declared_repo`), else *fallback_repo* -- so a child
    that inherits its parent's `repo:` counts, and the overlap agrees with the
    closure's repository resolution. Propagates `OSError` from a ledger read;
    `assemble_guidance` drops the stream on it. A ledger that is not UTF-8 keeps
    its recovered entries and adds its `damage` to the returned warnings.

    The nearest Epic/Release ancestor's ledger is skipped (`covered_epic`): the
    `epic_brief` carried-context slot carries its answered entries inline.
    """
    covered = covered_epic(items, item)
    skip = covered.path if covered is not None else None
    why: dict[str, str] = {item.path: "own ledger"}
    for ancestor in reversed(item.ancestor_paths):
        if ancestor != skip:
            why.setdefault(ancestor, "ancestor ledger")
    index = item_index(tuple(items))

    def resolved(x: WorkItem) -> str | None:
        return declared_repo(x, index)[0] or fallback_repo

    repo = resolved(item)
    overlapping = sorted(
        other.path
        for other in items
        if other.path not in why
        and other.path != skip
        and not other.archived
        and other.work_status not in TERMINAL_STATUSES
        and resolved(other) == repo
        and affects_overlap(code_affects(other.affects), code_affects(item.affects))
    )
    for path in overlapping:
        why[path] = f"affects overlap with {path}"

    titles = {other.path: other.title for other in items}
    candidates: list[Candidate] = []
    warnings: list[str] = []
    missing = 0
    for owner, relation in why.items():  # insertion order: own, ancestors, overlaps
        ref = ledger_ref(owner)
        group = page_heading(titles.get(owner) or owner, ref.resource)
        parsed = _decisions.load(ref.path(bundle_root))
        if parsed.damage is not None:
            warnings.append(f"decision ledgers unreadable: {parsed.damage}")
        for decision in parsed.entries:
            if decision.status != "answered":
                continue
            answer = prose_block(decision, "Answer")
            if not answer:
                missing += 1
                continue
            text = ledger_block(decision.id, decision.question, answer)
            entry = GuidanceEntry("ledger", ref.resource, decision.id, relation, text, _tokens(text))
            candidates.append(Candidate("ledger", group, entry))
    if missing:
        warnings.append(MISSING_ANSWER_WARNING.format(count=missing))
    return candidates, tuple(warnings)


def _read_document(root: Path, item: WorkItem, source_id: str) -> tuple[str | None, str | None]:
    """The text of the item's `sources[]` entry *source_id*, and a note when it could not be used.

    The entry is found by id, so a configured artifact name works. Text is
    `None` when none is registered, or when the document is missing,
    unreadable, outside the bundle or blank; the note then names it.
    """
    resource = next((s.resource for s in item.sources if s.id == source_id and s.resource), None)
    if resource is None:
        return None, None
    try:
        text = confined_member(root, resource.lstrip("/")).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None, f"{source_id} document {resource} could not be read"
    if not text.strip():
        return None, f"{source_id} document {resource} is blank"
    return text, None


def _stage_documents(root: Path, item: WorkItem, phase: str) -> tuple[tuple[str, ...], str | None]:
    """The texts the stage query appends to the item's own, and a note when a document could not be used.

    The design is the text when it is usable, else the plan stands in. At
    execute a design is followed by the file paths the plan names in
    backticks, unique and sorted; an unusable plan then only loses them. Only
    those two documents are read. The note names every registered document
    that could not be read, and is returned only when no text is left.
    """
    design, design_note = _read_document(root, item, "design")
    plan, plan_note = _read_document(root, item, "plan")
    if design is None:
        if plan is not None:
            return (plan,), None
        notes = [note for note in (design_note, plan_note) if note]
        return (), "; ".join(notes) or None
    if phase == EXECUTE and plan is not None:
        paths = sorted(set(_PLAN_PATH.findall(plan)))
        if paths:
            return (design, " ".join(paths)), None
    return (design,), None


def _select_claims(
    layout: WorkspaceLayout, bundle: Bundle, items: Sequence[WorkItem], item: WorkItem, phase: str
) -> tuple[Selection | None, list[str]]:
    """The claims selection for *item* at *phase* and its warnings, at most one per failure.

    `None` when the stage selects nothing or no selection could be made. The
    claims index is read only once a repository and some text are in hand.
    """
    if phase not in SELECTING_STAGES:
        return None, []
    try:
        repo, repo_warning = _item_repo(layout, item, item_index(tuple(items)))
    except (OSError, WorkspaceError) as exc:
        return None, [f"repository unresolved: {exc}; claims skipped"]
    if repo is None:
        return None, [repo_warning or NO_REPO_WARNING]
    documents, problem = _stage_documents(bundle.root, item, phase)
    if not documents:
        return None, [f"{NO_TEXT_WARNING} ({problem})" if problem else NO_TEXT_WARNING]
    warnings: list[str] = []
    try:
        refresh = refresh_claims(bundle, layout.cache_dir)
        rows = read_claims(bundle, layout.cache_dir)
    except OSError as exc:
        return None, [f"claims index unavailable: {exc}; claims skipped"]
    if refresh.skipped:
        warnings.append(SKIPPED_CLAIMS_WARNING.format(count=len(refresh.skipped)))
    titles = {row.page: _title(bundle.concepts.get(row.page), row.page) for row in rows}
    selection = select(rows, titles, repo=repo, stage=phase, query=stage_query(item, documents))
    return selection, warnings


def assemble_guidance(
    layout: WorkspaceLayout,
    bundle: Bundle,
    items: Sequence[WorkItem],
    item: WorkItem,
    *,
    phase: str,
) -> Guidance:
    """Selected claims and answered ledger decisions for *item* at *phase*. Never raises
    for a content reason or a read failure; a tokenizer failure propagates as `TokenizerUnavailable`.

    Claims are selected at plan and execute (`_select_claims`); the item's
    repository is resolved as `gw wiki claims closure` resolves it
    (`commands._item_repo`): the nearest `repo:` over the item's ancestor
    chain, else the sole declared repository. Ledger overlap uses the same
    sole-declared-repository fallback. The code graph is not read.
    """
    selection, warnings = _select_claims(layout, bundle, items, item, phase)
    candidates = selected_candidates(selection) if selection is not None else []
    try:
        declared = declared_repositories(layout)
    except (OSError, WorkspaceError):
        declared = {}  # the repository resolution above already warned about the manifest
    fallback_repo = next(iter(declared)) if len(declared) == 1 else None
    try:
        ledger, ledger_warnings = ledger_candidates(bundle.root, items, item, fallback_repo=fallback_repo)
    except OSError as exc:
        warnings.append(f"decision ledgers unreadable: {exc}; ledger decisions skipped")
    else:
        candidates += ledger
        warnings.extend(ledger_warnings)
    return build_guidance(candidates, phase=phase, item_path=item.path, warnings=warnings, selection=selection)
