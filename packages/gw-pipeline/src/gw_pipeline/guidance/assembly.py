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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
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

from gw_pipeline.guidance import judge as judge_module
from gw_pipeline.guidance.judge import KEY_VARIABLE, Clock, JudgeOutcome, Sender, admit, entry_text
from gw_pipeline.guidance.ledger import MISSING_ANSWER_WARNING, ledger_candidates
from gw_pipeline.guidance.record import (
    GUIDANCE_SELECTOR_VERSION,
    JUDGED,
    OFFLINE,
    GuidanceRecord,
    LogLine,
    Mode,
    RecordedCandidate,
    RecordedEntry,
    RecordError,
    append_log,
    query_hash,
    read_record,
    record_path,
    write_record,
)
from gw_pipeline.guidance.render import (
    Candidate,
    GuidanceEntry,
    claim_block,
    render_guidance,
)
from gw_pipeline.guidance.selection import (
    SELECTING_STAGES,
    TEXT_MATCH,
    Selection,
    SelectionCandidate,
    select,
    stage_query,
)
from gw_pipeline.members import confined_member

__all__ = [
    "JUDGED_WHY",
    "JUDGE_FAILED_WARNING",
    "JUDGE_SKIPPED_WARNING",
    "MISSING_ANSWER_WARNING",
    "NO_REPO_WARNING",
    "NO_TEXT_WARNING",
    "RECORD_UNUSABLE_WARNING",
    "SKIPPED_CLAIMS_WARNING",
    "TOKENS_UNAVAILABLE_WARNING",
    "Guidance",
    "GuidanceEntry",
    "JudgeRequest",
    "SelectedHalf",
    "TokenCounter",
    "assemble_guidance",
    "build_guidance",
    "remove_guidance",
    "selected_candidates",
    "selected_half",
    "write_guidance",
]

SKIPPED_CLAIMS_WARNING: Final = (
    "malformed claim entries skipped by the claims index: {count} (see `gw wiki claims refresh`)"
)
NO_REPO_WARNING: Final = "no repository resolved for the item; no claims selected"
NO_TEXT_WARNING: Final = "no claims selected: there was no text to match"
TOKENS_UNAVAILABLE_WARNING: Final = "token counting failed: {cause}; guidance sent without token counts"
RECORD_UNUSABLE_WARNING: Final = "guidance record {path} unusable ({cause}); selection recomputed and overwritten"
RECORD_NOT_WRITTEN_WARNING: Final = "guidance record not written: {path}: {cause}"
LOG_NOT_WRITTEN_WARNING: Final = "guidance log not appended: {path}: {cause}"
#: The judge's two warnings (D-009); neither changes routing or the exit code.
JUDGE_SKIPPED_WARNING: Final = (
    "judge skipped: AI_GATEWAY_API_KEY is not set; sent the offline top 3, not judged "
    "(set workflow.guidance.judge: false in the local workflow file to stop this)"
)
JUDGE_FAILED_WARNING: Final = "judge failed ({reason}); sent the offline top 3, not judged"
#: The `why` of an entry the judge admitted.
JUDGED_WHY: Final = "judged"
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
    #: None when selection did not run (the cases `judged` is None); True when
    #: the selected half came from the stage's kept record, False when it was
    #: computed this run.
    reused: bool | None = None


@dataclass(frozen=True, slots=True)
class JudgeRequest:
    """The judge setting is on. *environ* is the environment the caller passed;
    only `AI_GATEWAY_API_KEY` is read from it (D-002). *sender* and *clock*
    default to `judge.post`, looked up at call time, and the monotonic clock."""

    environ: Mapping[str, str]
    sender: Sender | None = None
    clock: Clock | None = None


@dataclass(frozen=True, slots=True)
class SelectedHalf:
    """The packet's selected half: the admitted claims and ADR decisions in rank
    order, each with everything the packet shows for it, and whether a judge's
    result was used. Made by a fresh selection (`selected_half`) or read back
    from a stage's record; rendering takes either alike."""

    entries: tuple[RecordedEntry, ...]
    judged: bool


def build_guidance(
    candidates: Sequence[Candidate],
    *,
    phase: str,
    item_path: str,
    warnings: Sequence[str] = (),
    selection: Selection | None = None,
    judged: bool | None = None,
    reused: bool | None = None,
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
        reused=reused,
    )


def write_guidance(guidance: Guidance, target: Path) -> Path | None:
    """Write *guidance* to *target*; `None`, writing nothing, when it has no entry.

    A file already holding exactly the rendered packet is left untouched, so
    its mtime does not move (D-011); `target` is still returned. Propagates
    `OSError`: the caller turns it into a warning."""
    if not guidance.entries:
        return None
    try:
        if target.read_bytes() == guidance.rendered.encode("utf-8"):
            return target
    except FileNotFoundError:
        pass
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(guidance.rendered, encoding="utf-8", newline="\n")
    return target


def remove_guidance(target: Path) -> bool:
    """Remove a stale packet file at *target*; whether one was there.
    Propagates `OSError`: the caller turns it into a warning."""
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    return True


def _member_link(concept_id: str) -> str:
    return f"/{concept_id}.md"


def _title(document: Document | None, fallback: str) -> str:
    title = None if document is None else document.fm.title
    return title if isinstance(title, str) and title.strip() else fallback


def _recorded(chosen: SelectionCandidate, score: float | None = None) -> RecordedEntry:
    return RecordedEntry(
        kind=chosen.row.kind,
        id=chosen.row.id,
        page=chosen.row.page,
        title=chosen.title,
        claim=chosen.row.claim,
        constrains=tuple(chosen.row.constrains),
        score=score,
    )


def selected_half(selection: Selection, *, judged: bool = False) -> SelectedHalf:
    """The selected half of a fresh *selection*: its admitted entries, in rank order."""
    return SelectedHalf(tuple(_recorded(chosen) for chosen in selection.admitted), judged)


def judged_half(selection: Selection, scores: Mapping[int, float]) -> SelectedHalf:
    """The judge's selected half: `judge.admit` over *scores*, each entry carrying its score.

    *scores* is keyed by index into `selection.candidates`, which is offline
    rank order (`_judge` sends the texts in that order), so `admit`'s tie-break
    by index is the tie-break by offline rank D-006 asks for.
    """
    return SelectedHalf(tuple(_recorded(selection.candidates[index], scores[index]) for index in admit(scores)), True)


def selected_candidates(selected: SelectedHalf | Selection, count: TokenCounter | None = None) -> list[Candidate]:
    """The admitted claims and ADR decisions of *selected*, in packet order, each with its judge score if any."""
    count = count if count is not None else TokenCounter()
    half = selected_half(selected) if isinstance(selected, Selection) else selected
    candidates: list[Candidate] = []
    for chosen in half.entries:
        path = _member_link(chosen.page)
        text = claim_block(chosen.id, chosen.claim, chosen.constrains, title=chosen.title, path=path)
        why = TEXT_MATCH if chosen.score is None else JUDGED_WHY
        entry = GuidanceEntry(chosen.kind, path, chosen.id, why, text, count(text), chosen.score)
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


@dataclass(frozen=True, slots=True)
class _Kept:
    """Where a stage's selection is kept and logged, and whether to select again regardless."""

    records_dir: Path | None
    log_path: Path | None
    refresh: bool
    now: datetime
    judge: JudgeRequest | None = None

    @property
    def mode(self) -> Mode:
        return OFFLINE if self.judge is None else JUDGED


@dataclass(frozen=True, slots=True)
class _Selected:
    selection: Selection | None  # None when reused, or when nothing was selected
    half: SelectedHalf | None  # None when selection did not run
    reused: bool | None
    warnings: list[str]


def _skipped(warning: str | None = None) -> _Selected:
    return _Selected(None, None, None, [warning] if warning else [])


def _stamp(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _record_of(
    selection: Selection, half: SelectedHalf, digest: str, at: str, mode: Mode, scores: Mapping[int, float] | None
) -> GuidanceRecord:
    """The record of one computation: every candidate's text-match score beside its judge score, if judged."""
    chosen = {(entry.page, entry.id) for entry in half.entries}
    return GuidanceRecord(
        selector_version=GUIDANCE_SELECTOR_VERSION,
        query_hash=digest,
        mode=mode,
        judged=half.judged,
        computed_at=at,
        admitted=half.entries,
        candidates=tuple(
            RecordedCandidate(
                c.row.id,
                c.row.page,
                c.score,
                None if scores is None else scores[index],
                (c.row.page, c.row.id) in chosen,
            )
            for index, c in enumerate(selection.candidates)
        ),
    )


def _keep(
    kept: _Kept,
    item: WorkItem,
    phase: str,
    record: GuidanceRecord,
    outcome: JudgeOutcome | None,
) -> list[str]:
    """Log the computation, and overwrite the stage's record unless a judge that should have run did not.

    A failed or skipped judge is logged but not kept, so the next run in the
    stage tries the judge again (one packet per stage D-002). A warning per
    failure to write (D-004, D-007).
    """
    warnings: list[str] = []
    keep = outcome is None or outcome.status == "judged"
    if kept.records_dir is not None and keep:
        path = record_path(kept.records_dir, item.path, phase)
        try:
            write_record(path, record)
        except OSError as exc:
            warnings.append(RECORD_NOT_WRITTEN_WARNING.format(path=path, cause=exc))
    if kept.log_path is not None:
        line = LogLine(
            at=record.computed_at,
            item_path=item.path,
            phase=phase,
            query_hash=record.query_hash,
            mode=record.mode,
            judged=record.judged,
            judge_latency_ms=None if outcome is None else outcome.wall_ms,
            judge_failure=outcome is not None and outcome.status != "judged",
            admitted=tuple(c for c in record.candidates if c.admitted),
            judge_model=None if outcome is None else outcome.model,
            judge_outcome=None if outcome is None else outcome.outcome,
            judge_retries=None if outcome is None else outcome.retries,
            judge_input_tokens=None if outcome is None else outcome.input_tokens,
            judge_cost=None if outcome is None else outcome.cost,
        )
        try:
            append_log(kept.log_path, line)
        except OSError as exc:
            warnings.append(LOG_NOT_WRITTEN_WARNING.format(path=kept.log_path, cause=exc))
    return warnings


def _reusable(kept: _Kept, item: WorkItem, phase: str, digest: str) -> tuple[GuidanceRecord | None, list[str]]:
    """The stage's record when its key matches this run's, and a warning when it was unusable (D-005)."""
    if kept.records_dir is None or kept.refresh:
        return None, []
    path = record_path(kept.records_dir, item.path, phase)
    try:
        record = read_record(path)
    except RecordError as exc:
        return None, [RECORD_UNUSABLE_WARNING.format(path=path, cause=exc)]
    # With the judge on, only a judged record is reused (one packet per stage D-002).
    if (
        record is not None
        and record.matches(query_hash=digest, mode=kept.mode)
        and (kept.judge is None or record.judged)
    ):
        return record, []
    return None, []


def _judge(kept: _Kept, phase: str, selection: Selection) -> JudgeOutcome:
    """Ask the judge to score every candidate of *selection*, zero text-match ones included (D-006)."""
    assert kept.judge is not None
    texts = [entry_text(candidate.title, candidate.row.claim) for candidate in selection.candidates]
    return judge_module.judge(
        phase,
        selection.query,
        texts,
        api_key=kept.judge.environ.get(KEY_VARIABLE),
        sender=kept.judge.sender,
        clock=kept.judge.clock,
    )


def _judge_warning(outcome: JudgeOutcome) -> str:
    if outcome.status == "skipped":
        return JUDGE_SKIPPED_WARNING
    return JUDGE_FAILED_WARNING.format(reason=outcome.reason)


def _select_claims(
    layout: WorkspaceLayout,
    bundle: Bundle,
    items: Sequence[WorkItem],
    item: WorkItem,
    phase: str,
    kept: _Kept,
) -> _Selected:
    """The selected half for *item* at *phase*, whether it was reused, and its warnings.

    Nothing is selected at design or finish, or when no stage query can be
    built. Otherwise the stage's record is reused when its key matches (D-002),
    without reading the claims index; else claims are selected, and the record
    is overwritten and the computation logged.
    """
    if phase not in SELECTING_STAGES:
        return _skipped()
    try:
        repo, repo_warning = _item_repo(layout, item, item_index(tuple(items)))
    except (OSError, WorkspaceError) as exc:
        return _skipped(f"repository unresolved: {exc}; claims skipped")
    if repo is None:
        return _skipped(repo_warning or NO_REPO_WARNING)
    documents, problem = _stage_documents(bundle.root, item, phase)
    if not documents:
        return _skipped(f"{NO_TEXT_WARNING} ({problem})" if problem else NO_TEXT_WARNING)
    query = stage_query(item, documents)
    digest = query_hash(query)
    record, warnings = _reusable(kept, item, phase, digest)
    if record is not None:
        return _Selected(None, SelectedHalf(record.admitted, record.judged), True, warnings)
    try:
        refresh = refresh_claims(bundle, layout.cache_dir)
        rows = read_claims(bundle, layout.cache_dir)
    except OSError as exc:
        return _Selected(None, None, None, [*warnings, f"claims index unavailable: {exc}; claims skipped"])
    if refresh.skipped:
        warnings.append(SKIPPED_CLAIMS_WARNING.format(count=len(refresh.skipped)))
    titles = {row.page: _title(bundle.concepts.get(row.page), row.page) for row in rows}
    selection = select(rows, titles, repo=repo, stage=phase, query=query)
    half = selected_half(selection)
    outcome: JudgeOutcome | None = None
    scores: Mapping[int, float] | None = None
    mode = OFFLINE
    if kept.judge is not None and selection.candidates:
        outcome = _judge(kept, phase, selection)
        mode = JUDGED
        if outcome.scores is not None:
            scores = outcome.scores
            half = judged_half(selection, scores)
        else:
            warnings.append(_judge_warning(outcome))
    record = _record_of(selection, half, digest, _stamp(kept.now), mode, scores)
    warnings.extend(_keep(kept, item, phase, record, outcome))
    return _Selected(selection, half, False, warnings)


def assemble_guidance(
    layout: WorkspaceLayout,
    bundle: Bundle,
    items: Sequence[WorkItem],
    item: WorkItem,
    *,
    phase: str,
    records_dir: Path | None = None,
    log_path: Path | None = None,
    refresh: bool = False,
    now: datetime | None = None,
    judge: JudgeRequest | None = None,
) -> Guidance:
    """The answered ledger decisions that bind *item* at *phase*, then the selected claims.
    Never raises for a content reason, a read failure or a tokenizer failure.

    Claims are selected at plan and execute (`_select_claims`); the item's
    repository is resolved as `gw wiki claims closure` resolves it
    (`commands._item_repo`): the nearest `repo:` over the item's ancestor
    chain, else the sole declared repository. Ledger decisions come from the
    item's own and its ancestors' ledgers (`ledger.ledger_candidates`) and are
    rebuilt on every call (D-001). The code graph is not read.

    With *records_dir*, the stage's selected half is kept in a record there and
    reused while its key matches; *refresh* selects again and overwrites it.
    With *log_path*, every computation appends one line there. *now* stamps
    both; it defaults to the clock.

    With *judge* (the judge setting is on), plan and execute ask the hosted
    judge to score every candidate once selection has run with at least one,
    and admit `judge.admit`'s entries; when it cannot run (no key, a failure),
    the offline top three are sent with one warning and the result is not kept.
    Design, finish and a stage whose selection was skipped make no call.
    """
    count = TokenCounter()
    kept = _Kept(records_dir, log_path, refresh, now if now is not None else datetime.now(UTC), judge)
    chosen = _select_claims(layout, bundle, items, item, phase, kept)
    warnings = chosen.warnings
    ledger, ledger_warnings = ledger_candidates(bundle.root, items, item, stage=phase, count=count)
    candidates = ledger + (selected_candidates(chosen.half, count) if chosen.half is not None else [])
    warnings.extend(ledger_warnings)
    return build_guidance(
        candidates,
        phase=phase,
        item_path=item.path,
        warnings=warnings,
        selection=chosen.selection,
        judged=None if chosen.half is None else chosen.half.judged,
        reused=chosen.reused,
        count=count,
    )
