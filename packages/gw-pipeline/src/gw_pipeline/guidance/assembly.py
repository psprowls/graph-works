"""Deterministic guidance assembly for `gw work next` (epic decision 8).

Two streams, the answered ledger decisions that bind the item, then the
selected claims and ADR decisions, in packet order. Claims are selected at
plan and execute only: the three that best match the item's text
(`guidance.selection`). Every ledger decision that binds the item is delivered
(`guidance.ledger`). Nothing here raises for a content reason, a read failure
or a tokenizer failure, and every one of them is a warning on the returned
`Guidance`. `count_tokens` may fetch its encoding over the network; when it
fails, guidance is still sent, with no counts at all and one warning (D-004).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from gw_kernel.guidance.claims import read_claims, refresh_claims
from gw_kernel.guidance.commands import _item_repo
from gw_kernel.workspace.errors import WorkspaceError
from gw_kernel.workspace.layout import WorkspaceLayout
from okf_io import Bundle, Document
from tokens_io import count_tokens
from work_tracker_okf.items import WorkItem, item_index
from work_tracker_okf.pipeline import EXECUTE

from gw_pipeline.guidance.ledger import MISSING_ANSWER_WARNING, ledger_candidates
from gw_pipeline.guidance.render import (
    Candidate,
    GuidanceEntry,
    claim_block,
    render_guidance,
)
from gw_pipeline.guidance.selection import SELECTING_STAGES, TEXT_MATCH, Selection, select, stage_query
from gw_pipeline.members import confined_member

__all__ = [
    "MISSING_ANSWER_WARNING",
    "NO_REPO_WARNING",
    "NO_TEXT_WARNING",
    "SKIPPED_CLAIMS_WARNING",
    "TOKENS_UNAVAILABLE_WARNING",
    "Guidance",
    "GuidanceEntry",
    "TokenCounter",
    "assemble_guidance",
    "build_guidance",
    "selected_candidates",
    "write_guidance",
]

SKIPPED_CLAIMS_WARNING: Final = (
    "malformed claim entries skipped by the claims index: {count} (see `gw wiki claims refresh`)"
)
NO_REPO_WARNING: Final = "no repository resolved for the item; no claims selected"
NO_TEXT_WARNING: Final = "no claims selected: there was no text to match"
TOKENS_UNAVAILABLE_WARNING: Final = "token counting failed: {cause}; guidance sent without token counts"
#: A repository file path named in backticks in a plan document.
_PLAN_PATH: Final = re.compile(r"`([\w./\-]+/[\w.\-]+\.\w+)")


class TokenCounter:
    """`count_tokens`, all or nothing for one result: after the first failure
    no further count is tried and every later call answers `None`."""

    __slots__ = ("failure",)

    def __init__(self) -> None:
        self.failure: str | None = None

    def __call__(self, text: str) -> int | None:
        if self.failure is not None:
            return None
        try:
            return count_tokens(text)
        except (OSError, ValueError) as exc:
            self.failure = str(exc)
            return None


@dataclass(frozen=True, slots=True)
class Guidance:
    phase: str
    entries: tuple[GuidanceEntry, ...]  # in assembly order
    warnings: tuple[str, ...]
    rendered: str  # the file body; "" when entries is empty
    tokens: int | None  # count_tokens(rendered); None when counting failed
    selection: Selection | None = None  # None when the stage selects nothing or selection was skipped
    #: None when selection did not run; False when it ran and no judge's result
    #: was used, even if nothing was admitted; True only when one was (D-003).
    judged: bool | None = None


def build_guidance(
    candidates: Sequence[Candidate],
    *,
    phase: str,
    item_path: str,
    warnings: Sequence[str] = (),
    selection: Selection | None = None,
    judged: bool | None = None,
    count: TokenCounter | None = None,
) -> Guidance:
    """The guidance for *candidates*. When *count* has failed, here or while
    the candidates were sized, every count is dropped and one warning added."""
    count = count if count is not None else TokenCounter()
    rendered = render_guidance(phase, item_path, candidates, judged=judged)
    tokens = count(rendered) if rendered else 0
    entries = tuple(candidate.entry for candidate in candidates)
    notes = tuple(warnings)
    if count.failure is not None:
        entries = tuple(replace(entry, tokens=None) for entry in entries)
        tokens = None
        notes = (*notes, TOKENS_UNAVAILABLE_WARNING.format(cause=count.failure))
    return Guidance(
        phase=phase,
        entries=entries,
        warnings=notes,
        rendered=rendered,
        tokens=tokens,
        selection=selection,
        judged=judged,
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


def selected_candidates(selection: Selection, count: TokenCounter | None = None) -> list[Candidate]:
    """The admitted claims and ADR decisions of *selection*, in rank order, unscored."""
    count = count if count is not None else TokenCounter()
    candidates: list[Candidate] = []
    for chosen in selection.admitted:
        row = chosen.row
        path = _member_link(row.page)
        text = claim_block(row.id, row.claim, row.constrains, title=chosen.title, path=path)
        entry = GuidanceEntry(row.kind, path, row.id, TEXT_MATCH, text, count(text))
        candidates.append(Candidate("selected", None, entry))
    return candidates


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
    """The answered ledger decisions that bind *item* at *phase*, then the selected claims.
    Never raises for a content reason, a read failure or a tokenizer failure.

    Claims are selected at plan and execute (`_select_claims`); the item's
    repository is resolved as `gw wiki claims closure` resolves it
    (`commands._item_repo`): the nearest `repo:` over the item's ancestor
    chain, else the sole declared repository. Ledger decisions come from the
    item's own and its ancestors' ledgers (`ledger.ledger_candidates`). The
    code graph is not read.
    """
    count = TokenCounter()
    selection, warnings = _select_claims(layout, bundle, items, item, phase)
    ledger, ledger_warnings = ledger_candidates(bundle.root, items, item, stage=phase, count=count)
    candidates = ledger + (selected_candidates(selection, count) if selection is not None else [])
    warnings.extend(ledger_warnings)
    return build_guidance(
        candidates,
        phase=phase,
        item_path=item.path,
        warnings=warnings,
        selection=selection,
        judged=None if selection is None else False,
        count=count,
    )
