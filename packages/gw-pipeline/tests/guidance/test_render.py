"""The guidance packet's markdown: ledger section, then the flat selected section."""

from __future__ import annotations

from gw_pipeline.guidance.render import (
    JUDGED_SENTENCE,
    LEDGER_SENTENCE,
    NOT_JUDGED_SENTENCE,
    Candidate,
    GuidanceEntry,
    claim_block,
    ledger_block,
    page_heading,
    render_guidance,
)

LEDGER = "/work/e/children/f/references/00-decisions.md"
EPIC_LEDGER = "/work/e/references/00-decisions.md"


def _ledger(group: str, decision_id: str, question: str, answer: str) -> Candidate:
    text = ledger_block(decision_id, question, answer)
    return Candidate("ledger", group, GuidanceEntry("ledger", LEDGER, decision_id, "own ledger", text, 1))


def _selected(entry_id: str, claim: str, title: str, path: str, constrains: tuple[str, ...] = ()) -> Candidate:
    text = claim_block(entry_id, claim, constrains, title=title, path=path)
    return Candidate("selected", None, GuidanceEntry("claim", path, entry_id, "text match", text, 1))


OWN = page_heading("Parent feature", LEDGER)
EPIC = page_heading("The epic", EPIC_LEDGER)
WALK = _selected(
    "C5",
    "The walk skips dot-directories.",
    "okf-io core invariants",
    "/docs/reference/okf-io-core-invariants.md",
    ("packages/okf-io/src/okf_io/bundle.py",),
)
EDIT = _selected(
    "D1", "Work items are edited by hand, with no edit verb.", "Work items are hand-edited", "/adrs/hand-edited.md"
)
STORE = _ledger(OWN, "D-001", "Which store holds the record?", "The workspace cache, because it is local.")


def test_empty_renders_nothing() -> None:
    assert render_guidance("plan", "work/a", (), judged=False) == ""


def test_a_selected_bullet_leads_with_its_text_and_ends_with_its_source_and_id() -> None:
    assert claim_block("C2", "The walk\n  skips dots.", (), title="T", path="/t.md") == (
        "- The walk skips dots. ([T](/t.md), C2)"
    )
    assert claim_block("D1", "X.", ("a.py", "b/"), title="Some\n ADR", path="/adrs/x.md") == (
        "- X. _(constrains: `a.py`, `b/`)_ ([Some ADR](/adrs/x.md), D1)"
    )


def test_a_ledger_bullet_labels_its_answer_and_flattens_whitespace() -> None:
    assert ledger_block("D-3", "Keep machines with\n their modes", "This one,\n\nbecause.") == (
        "- **D-3** Keep machines with their modes **Answer:** This one, because."
    )
    assert page_heading("T\n x", "/adrs/x.md") == "### [T x](/adrs/x.md)"


def test_a_plan_packet_with_both_sections() -> None:
    rendered = render_guidance(
        "plan",
        "work/e/children/f",
        (STORE, _ledger(EPIC, "D-004", "Epic rule?", "Yes."), WALK, EDIT),
        judged=False,
    )
    assert rendered == (
        "# Guidance packet: plan: work/e/children/f\n\n"
        "## Decisions that apply to this item\n\n"
        f"{LEDGER_SENTENCE}\n\n"
        f"### [Parent feature]({LEDGER})\n\n"
        "- **D-001** Which store holds the record? **Answer:** The workspace cache, because it is local.\n\n"
        f"### [The epic]({EPIC_LEDGER})\n\n"
        "- **D-004** Epic rule? **Answer:** Yes.\n\n"
        "## Selected claims and decisions\n\n"
        f"{NOT_JUDGED_SENTENCE}\n\n"
        "- The walk skips dot-directories. _(constrains: `packages/okf-io/src/okf_io/bundle.py`)_ "
        "([okf-io core invariants](/docs/reference/okf-io-core-invariants.md), C5)\n"
        "- Work items are edited by hand, with no edit verb. ([Work items are hand-edited](/adrs/hand-edited.md), D1)\n"
    )


def test_the_ledger_section_comes_first_whatever_order_entries_arrive_in() -> None:
    assert render_guidance("plan", "w", (WALK, STORE, EDIT), judged=False) == render_guidance(
        "plan", "w", (STORE, WALK, EDIT), judged=False
    )


def test_a_design_packet_has_only_the_ledger_section() -> None:
    second = _ledger(OWN, "D-002", "Two?", "Both.")
    rendered = render_guidance("design", "work/a", (STORE, second), judged=None)
    assert rendered == (
        "# Guidance packet: design: work/a\n\n"
        "## Decisions that apply to this item\n\n"
        f"{LEDGER_SENTENCE}\n\n"
        f"### [Parent feature]({LEDGER})\n\n"
        "- **D-001** Which store holds the record? **Answer:** The workspace cache, because it is local.\n"
        "- **D-002** Two? **Answer:** Both.\n"
    )
    assert "## Selected" not in rendered and NOT_JUDGED_SENTENCE not in rendered


def test_a_plan_packet_with_only_the_ledger_section_carries_no_marker() -> None:
    rendered = render_guidance("plan", "work/a", (STORE,), judged=False)
    assert "## Selected claims and decisions" not in rendered
    assert NOT_JUDGED_SENTENCE not in rendered and JUDGED_SENTENCE not in rendered


def test_a_selected_only_packet() -> None:
    assert render_guidance("execute", "work/a", (WALK,), judged=False) == (
        "# Guidance packet: execute: work/a\n\n"
        "## Selected claims and decisions\n\n"
        f"{NOT_JUDGED_SENTENCE}\n\n"
        f"{WALK.entry.text}\n"
    )


def test_the_marker_sentence_follows_judged() -> None:
    assert NOT_JUDGED_SENTENCE == (
        "Chosen by text match and not judged for relevance, so some may not apply. Follow the ones that do."
    )
    assert JUDGED_SENTENCE == "Selected as relevant to this item. Follow them where they apply."
    judged = render_guidance("plan", "w", (WALK,), judged=True)
    assert JUDGED_SENTENCE in judged and NOT_JUDGED_SENTENCE not in judged
    for unjudged in (False, None):
        text = render_guidance("plan", "w", (WALK,), judged=unjudged)
        assert NOT_JUDGED_SENTENCE in text and JUDGED_SENTENCE not in text


def test_two_selected_entries_from_different_pages_may_share_an_id() -> None:
    a = _selected("D1", "First.", "ADR A", "/adrs/a.md")
    b = _selected("D1", "Second.", "ADR B", "/adrs/b.md")
    rendered = render_guidance("plan", "w", (a, b), judged=False)
    assert rendered.endswith("- First. ([ADR A](/adrs/a.md), D1)\n- Second. ([ADR B](/adrs/b.md), D1)\n")
    assert "###" not in rendered


def test_old_shape_markers_are_gone() -> None:
    rendered = render_guidance("plan", "w", (STORE, WALK), judged=False)
    for gone in ("## Claims", "## Decisions in flight", "regenerated on every run", " — "):
        assert gone not in rendered
