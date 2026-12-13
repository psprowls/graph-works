"""Offline selection: candidates, the stage query, order and admission."""

from __future__ import annotations

import pytest
from gw_kernel.guidance.claims import ClaimRow
from gw_pipeline.guidance import selection as sel
from work_tracker_okf.items import WorkItem

PHASES = ("design", "plan", "execute", "finish")


def _row(
    page: str,
    row_id: str = "C1",
    claim: str = "words",
    *,
    about: tuple[str, ...] = ("pkg:o/r/a",),
    phases: tuple[str, ...] = PHASES,
    status: str | None = "stable",
    superseded: bool = False,
) -> ClaimRow:
    return ClaimRow(
        page=page,
        id=row_id,
        kind="claim",
        claim=claim,
        about=about,
        constrains=(),
        phases=phases,
        phase_source="derived" if phases == PHASES else "authored",
        page_status=status,
        superseded=superseded,
        superseded_by=None,
        tokens=1,
    )


def _pick(rows: list[ClaimRow], query: str, *, stage: str = "plan", repo: str = "r") -> sel.Selection:
    return sel.select(rows, {}, repo=repo, stage=stage, query=query)


def _admitted(selection: sel.Selection) -> list[str]:
    return [f"{c.row.page}:{c.row.id}" for c in selection.admitted]


# -- candidates -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("uri", "repo"),
    [
        ("repo:o/r", "r"),
        ("pkg:o/r/a", "r"),
        ("file:o/r/packages/a/x.py", "r"),
        ("dependency:o/r/pypi/ruamel.yaml", "r"),
        ("pkg:o/x/r", "x"),
        ("builtin:o/r", None),
        ("builtin:okf", None),
        ("no-colon", None),
        ("repo:solo", None),
        ("repo:o/", None),
    ],
)
def test_the_repository_is_the_second_segment_of_the_uri(uri: str, repo: str | None) -> None:
    assert sel.repo_of_uri(uri) == repo


def test_only_live_phase_matching_entries_about_the_repository_are_candidates() -> None:
    rows = [
        _row("live", "C1", "shared word"),
        _row("old", "C1", "shared word", superseded=True),
        _row("gone", "C1", "shared word", status="deprecated"),
        _row("other", "C1", "shared word", about=("pkg:o/zzz/a",)),
        _row("builtin", "C1", "shared word", about=("builtin:o/r",)),
        _row("design-only", "C1", "shared word", phases=("design",)),
        _row("both", "C1", "shared word", about=("pkg:o/zzz/a", "pkg:o/r/b")),
        _row("namesake", "C1", "shared word", about=("pkg:o/x/r",)),
    ]
    got = _pick(rows, "shared word", stage="plan")
    assert sorted(c.row.page for c in got.candidates) == ["both", "live"]
    assert sorted(c.row.page for c in _pick(rows, "shared word", repo="zzz").candidates) == ["both", "other"]
    assert sorted(c.row.page for c in _pick(rows, "shared word", repo="x").candidates) == ["namesake"]
    assert sorted(c.row.page for c in _pick(rows, "shared word", stage="design").candidates) == [
        "both",
        "design-only",
        "live",
    ]


def test_a_phase_scoped_entry_is_dropped_at_the_other_stages() -> None:
    rows = [_row("p", phases=("plan",)), _row("e", phases=("execute",))]
    assert [c.row.page for c in _pick(rows, "words", stage="plan").candidates] == ["p"]
    assert [c.row.page for c in _pick(rows, "words", stage="execute").candidates] == ["e"]


def test_word_statistics_come_from_the_candidates_alone() -> None:
    # "rare" appears in one candidate; the filtered-out pages that also carry it must not lower its weight.
    kept = [_row("a", "C1", "rare thing"), _row("b", "C1", "common thing")]
    noise = [_row(f"n{i}", "C1", "rare thing", about=("pkg:o/zzz/a",)) for i in range(5)]
    alone = _pick(kept, "rare")
    with_noise = _pick(kept + noise, "rare")
    assert [c.score for c in alone.candidates] == [c.score for c in with_noise.candidates]


# -- the stage query ------------------------------------------------------------


def _item(**over: object) -> WorkItem:
    base: dict[str, object] = {
        "path": "work/feature-x",
        "page_path": "work/feature-x.md",
        "basename": "feature-x",
        "archived": False,
        "type": "Feature",
        "title": "A title",
        "description": "A description",
        "status": "stable",
        "work_status": "open",
        "phase": "plan",
        "effort": None,
        "blast_radius": None,
        "target": None,
        "opened": "2026-09-01",
        "updated": "2026-09-01",
        "affects": ("packages/a", "gw:workspace"),
        "parent_path": None,
        "ancestor_paths": (),
        "child_paths": (),
        "dependency_edges": (),
        "dependency_issues": (),
        "owner": None,
        "resolved_in": None,
        "superseded_by": None,
        "tags": ("t1", "t2"),
        "sources": (),
        "has_design_artifact": False,
        "has_plan_artifact": False,
        "version": None,
        "target_date": None,
        "released_at": None,
    }
    base.update(over)
    return WorkItem(**base)  # type: ignore[arg-type]


def test_the_query_is_the_items_own_text_then_each_document() -> None:
    query = sel.stage_query(_item(), ["design body", "more"])
    assert query == "A title A description t1 t2 Feature packages/a gw:workspace\ndesign body\nmore"


def test_the_query_without_documents_is_the_items_own_text() -> None:
    assert sel.stage_query(_item(), []) == "A title A description t1 t2 Feature packages/a gw:workspace"


# -- order and admission --------------------------------------------------------


def test_a_repeated_query_word_counts_for_more() -> None:
    # "beta" is rarer than "alpha", so each word once ranks beta's page first; the design that says
    # "alpha" three times outweighs it, so the repeats must reach the scorer.
    rows = [
        _row("a", "C1", "alpha cheese"),
        _row("b", "C1", "beta cheese"),
        _row("c", "C1", "alpha mango"),
        _row("d", "C1", "kiwi plum"),
        _row("e", "C1", "fig lime"),
    ]
    assert _admitted(_pick(rows, "alpha beta"))[0] == "b:C1"
    assert _admitted(_pick(rows, "alpha alpha alpha beta"))[0] == "a:C1"


def test_the_top_three_are_admitted_and_the_rest_are_listed_unadmitted() -> None:
    rows = [_row(p, "C1", "match " + "pad " * n) for n, p in enumerate("abcde")]
    got = _pick(rows, "match")
    assert len(got.admitted) == sel.OFFLINE_CAP == 3
    assert [c.admitted for c in got.candidates] == [True, True, True, False, False]
    assert all(c.score > 0 for c in got.candidates)


def test_a_zero_score_entry_is_listed_last_and_never_admitted() -> None:
    rows = [_row("a", "C1", "nothing"), _row("b", "C1", "match here")]
    got = _pick(rows, "match")
    assert [(c.row.page, c.admitted) for c in got.candidates] == [("b", True), ("a", False)]
    assert got.candidates[1].score == 0.0


def test_fewer_than_three_matches_admit_fewer_than_three() -> None:
    rows = [_row("a", "C1", "match"), _row("b", "C1", "other"), _row("c", "C1", "else"), _row("d", "C1", "more")]
    assert _admitted(_pick(rows, "match")) == ["a:C1"]


def test_no_candidates_and_no_query_words_select_nothing() -> None:
    assert _pick([], "match") == sel.Selection("match", ())
    assert _admitted(_pick([_row("a")], "")) == []
    assert [c.score for c in _pick([_row("a")], "").candidates] == [0.0]


def test_ties_break_by_page_then_id_whatever_the_input_order() -> None:
    rows = [_row("b", "C1", "same"), _row("a", "C2", "same"), _row("a", "C1", "same"), _row("c", "C1", "same")]
    forward = _pick(rows, "same")
    assert [(c.row.page, c.row.id) for c in forward.candidates] == [("a", "C1"), ("a", "C2"), ("b", "C1"), ("c", "C1")]
    assert _pick(list(reversed(rows)), "same") == forward


def test_the_title_is_scored_with_the_claim_text() -> None:
    rows = [_row("a", "C1", "plain"), _row("b", "C1", "plain")]
    got = sel.select(rows, {"a": "Walker", "b": "Other"}, repo="r", stage="plan", query="walker")
    assert [(c.row.page, c.title, c.admitted) for c in got.candidates] == [
        ("a", "Walker", True),
        ("b", "Other", False),
    ]
