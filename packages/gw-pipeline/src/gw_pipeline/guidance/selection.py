"""Offline selection of claims for a stage: filter, query, rank.

Pure: no IO, no clock. `assembly` reads the documents and the claims index and
calls `select`.

An entry is a candidate when its page is live (neither superseded nor
`deprecated`), at least one `about` URI names the item's repository, and its
`phase`, if authored, includes the stage. Candidates are scored on page title
plus claim text with `okf_ext.search`'s BM25 against the stage query, and the
best `OFFLINE_CAP` with a positive score are admitted.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from gw_kernel.guidance.claims import ClaimRow
from okf_ext.search import bm25_from_stats, tokenize
from work_tracker_okf.items import WorkItem
from work_tracker_okf.pipeline import EXECUTE, PLAN

__all__ = [
    "OFFLINE_CAP",
    "SELECTING_STAGES",
    "TEXT_MATCH",
    "Selection",
    "SelectionCandidate",
    "is_candidate",
    "repo_of_uri",
    "select",
    "stage_query",
]

#: How many top-scoring candidates are admitted.
OFFLINE_CAP: Final = 3
#: The stages that select claims; design and finish select nothing.
SELECTING_STAGES: Final = frozenset((PLAN, EXECUTE))
#: The `why` of an admitted entry.
TEXT_MATCH: Final = "text match"


@dataclass(frozen=True, slots=True)
class SelectionCandidate:
    """One candidate: its claim row, its page title, its text-match score and whether it was admitted."""

    row: ClaimRow
    title: str
    score: float
    admitted: bool


@dataclass(frozen=True, slots=True)
class Selection:
    """The stage query and every candidate in rank order, zero scores included."""

    query: str
    candidates: tuple[SelectionCandidate, ...]

    @property
    def admitted(self) -> tuple[SelectionCandidate, ...]:
        return tuple(candidate for candidate in self.candidates if candidate.admitted)


def repo_of_uri(uri: str) -> str | None:
    """The repository named by `<kind>:<org>/<repo>[/...]`: its second segment, else `None`.

    `builtin:` URIs carry no repository.
    """
    kind, separator, rest = uri.partition(":")
    if not separator or kind == "builtin":
        return None
    segments = rest.split("/")
    return segments[1] if len(segments) > 1 and segments[1] else None


def is_candidate(row: ClaimRow, *, repo: str, stage: str) -> bool:
    if row.superseded or row.page_status == "deprecated":
        return False
    if stage not in row.phases:
        return False
    return any(repo_of_uri(uri) == repo for uri in row.about)


def stage_query(item: WorkItem, documents: Sequence[str]) -> str:
    """The item's title, description, tags, type and `affects`, then each document on its own line."""
    front = " ".join((item.title, item.description, *item.tags, item.type, *item.affects))
    return "\n".join((front, *documents))


def select(rows: Sequence[ClaimRow], titles: Mapping[str, str], *, repo: str, stage: str, query: str) -> Selection:
    """Filter *rows* to candidates, then rank them against *query*.

    Filtering comes first, so word statistics come from the candidates alone.
    Ties break by page, then id; a candidate sharing no word with the query
    scores zero, is listed after the scored ones and is never admitted.
    """
    pool = sorted(
        (row for row in rows if is_candidate(row, repo=repo, stage=stage)),
        key=lambda row: (row.page, row.id),
    )
    texts = [Counter(tokenize(f"{titles.get(row.page, row.page)} {row.claim}")) for row in pool]
    # The query's words keep their repeats: BM25 adds a term's score once per
    # occurrence, so a word the design uses often counts for more. Dropping the
    # duplicates lowers the measured relevance of the top three.
    terms = tokenize(query)
    df = {term: sum(term in tf for tf in texts) for term in set(terms)}
    lengths = [sum(tf.values()) for tf in texts]
    postings = [(index, tf, lengths[index]) for index, tf in enumerate(texts) if any(term in tf for term in df)]
    scored = bm25_from_stats(total=len(pool), total_length=sum(lengths), df=df, postings=postings, query=terms)
    scores = dict(scored)
    ranked = [index for index, _ in scored] + [index for index in range(len(pool)) if index not in scores]
    candidates = tuple(
        SelectionCandidate(
            pool[index],
            titles.get(pool[index].page, pool[index].page),
            scores.get(index, 0.0),
            rank < OFFLINE_CAP and index in scores,
        )
        for rank, index in enumerate(ranked)
    )
    return Selection(query, candidates)
