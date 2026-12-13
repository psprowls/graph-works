"""The guidance packet's markdown.

Pure: no IO, no clock. `render_guidance` is the one place the packet's shape is
decided: the ledger decisions that apply come first, under their ledgers'
headings, then the selected claims and ADR decisions as one flat list in rank
order, each section opened by one sentence saying what it holds.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

Stream = Literal["ledger", "selected"]
EntryKind = Literal["claim", "decision", "ledger"]

#: The streams in packet order.
STREAMS: Final[tuple[Stream, ...]] = ("ledger", "selected")
STREAM_HEADINGS: Final[dict[Stream, str]] = {
    "ledger": "## Decisions that apply to this item",
    "selected": "## Selected claims and decisions",
}
LEDGER_SENTENCE: Final = "These were decided for this item or an ancestor. Follow them."
NOT_JUDGED_SENTENCE: Final = (
    "Chosen by text match and not judged for relevance, so some may not apply. Follow the ones that do."
)
JUDGED_SENTENCE: Final = "Selected as relevant to this item. Follow them where they apply."


@dataclass(frozen=True, slots=True)
class GuidanceEntry:
    """One admitted block. `why` is the closure match or ledger relation that admitted it.

    `score` is a judge's relevance on its 0 to 1 scale; `None` for every entry
    no judge scored, which is every ledger decision and every text-match entry.
    """

    kind: EntryKind
    path: str  # root-absolute link of the owning page or ledger
    id: str  # entry id or ledger id
    why: str
    text: str  # the rendered block
    tokens: int | None  # count_tokens(text); None when counting failed
    score: float | None = None


@dataclass(frozen=True, slots=True)
class Candidate:
    """An entry plus where it sits in the packet: its stream and, for a ledger
    decision, its ledger's `### …` heading. Selected entries have no heading."""

    stream: Stream
    group: str | None
    entry: GuidanceEntry


def _flat(text: str) -> str:
    return " ".join(text.split())


def page_heading(title: str, path: str) -> str:
    return f"### [{_flat(title)}]({path})"


def claim_block(entry_id: str, claim: str, constrains: Sequence[str], *, title: str, path: str) -> str:
    """A selected bullet: the text, any constrains paths, then the source link and the id.

    The id follows the link because claim and ADR decision ids are numbered per
    page, so only the two together identify an entry (D-001).
    """
    block = f"- {_flat(claim)}"
    if constrains:
        block += " _(constrains: " + ", ".join(f"`{constraint}`" for constraint in constrains) + ")_"
    return f"{block} ([{_flat(title)}]({path}), {entry_id})"


def ledger_block(decision_id: str, question: str, answer: str) -> str:
    """A ledger bullet; the answer is labelled because not every question ends in `?` (D-002)."""
    return f"- **{decision_id}** {_flat(question)} **Answer:** {_flat(answer)}"


def marker_sentence(judged: bool | None) -> str:
    """The selected section's opening sentence: the judged one only when a judge's result was used."""
    return JUDGED_SENTENCE if judged else NOT_JUDGED_SENTENCE


def render_guidance(phase: str, item_path: str, admitted: Sequence[Candidate], *, judged: bool | None) -> str:
    """The packet body; `""` when nothing was admitted.

    Streams are rendered in `STREAMS` order whatever order *admitted* is in,
    each keeping its own entries' order; a stream with no entries is left out.
    Within the ledger stream a `### …` heading opens each run of entries that
    share a group.
    """
    if not admitted:
        return ""
    lines = [f"# Guidance packet: {phase}: {item_path}"]
    for stream in STREAMS:
        entries = [candidate for candidate in admitted if candidate.stream == stream]
        if not entries:
            continue
        sentence = LEDGER_SENTENCE if stream == "ledger" else marker_sentence(judged)
        lines += ["", STREAM_HEADINGS[stream], "", sentence]
        group: str | None = None
        opened = False
        for candidate in entries:
            if candidate.group is not None and candidate.group != group:
                group = candidate.group
                lines += ["", candidate.group, ""]
                opened = True
            elif not opened:
                lines.append("")
                opened = True
            lines.append(candidate.entry.text)
    return "\n".join(lines) + "\n"
