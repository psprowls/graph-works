"""The ledger rule guidance and the Epic brief share: which ledgers, which decisions, size, failures."""

from __future__ import annotations

from pathlib import Path

import pytest
from gw_pipeline.guidance import ledger as gl
from okf_io import load_bundle
from work_tracker_okf.decisions import parse
from work_tracker_okf.items import IGNORE, WorkItem, load_items
from work_tracker_okf.pipeline import DESIGN, EXECUTE, PLAN

OUTER = "work/epic-o"
INNER = f"{OUTER}/children/epic-i"
PARENT = f"{INNER}/children/feature-p"
LEAF = f"{PARENT}/children/feature-l"
STAGES = (DESIGN, PLAN, EXECUTE, "finish")


def _item(root: Path, path: str, *, type: str = "Feature", affects: tuple[str, ...] = ("packages/a",)) -> None:
    lines = "".join(f"  - {a}\n" for a in affects)
    page = root / f"{path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: {type}\ntitle: T {path}\ndescription: d\nstatus: stable\nwork_status: open\n"
        f"phase: plan\neffort: medium\nopened: 2026-09-01\nupdated: 2026-09-01\nrepo: r\n"
        + (f"affects:\n{lines}" if affects else "affects: []\n")
        + "---\n\n## Plan\n",
        encoding="utf-8",
        newline="\n",
    )


def _ledger(root: Path, owner: str, body: str) -> Path:
    path = root / owner / "references" / "00-decisions.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Decisions\n\n" + body, encoding="utf-8", newline="\n")
    return path


def _entry(n: int, q: str, *, status: str = "answered", affects: str | None = None, answer: str | None = "Yes.") -> str:
    scope = f"affects: {affects}\n" if affects is not None else ""
    prose = f"\n**Answer:** {answer}\n" if answer else "\n**Rationale:** only.\n"
    return f"## D-{n:03d} — {q}\nstatus: {status}\n{scope}{prose}\n"


def _load(root: Path, path: str = LEAF) -> tuple[Path, tuple[WorkItem, ...], WorkItem]:
    bundle = load_bundle(root, ignore=IGNORE)
    items = tuple(load_items(bundle))
    return bundle.root, items, next(i for i in items if i.path == path)


def _count(text: str) -> int:
    return len(text.split())


def _world(root: Path) -> None:
    _item(root, OUTER, type="Epic", affects=())
    _item(root, INNER, type="Epic", affects=())
    _item(root, PARENT)
    _item(root, LEAF)
    _item(root, "work/feature-sharing")  # same affects, unrelated
    for owner in (OUTER, INNER, PARENT, LEAF, "work/feature-sharing"):
        _ledger(root, owner, _entry(1, f"{owner}?"))


@pytest.mark.parametrize("stage", STAGES)
def test_exactly_the_binding_ledgers_are_read_at_each_stage(tmp_path: Path, stage: str) -> None:
    _world(tmp_path)
    root, items, leaf = _load(tmp_path)
    got, warnings = gl.ledger_candidates(root, items, leaf, stage=stage, count=_count)
    expected = [(LEAF, "own ledger"), (PARENT, "ancestor ledger")]
    if stage not in gl.EPIC_BRIEF_STAGES:
        expected.append((INNER, "ancestor ledger"))
    expected.append((OUTER, "ancestor ledger"))
    assert [(c.entry.path, c.entry.why) for c in got] == [
        (f"/{owner}/references/00-decisions.md", why) for owner, why in expected
    ]
    assert warnings == ()


def test_the_epic_brief_covers_design_plan_and_execute() -> None:
    assert frozenset({DESIGN, PLAN, EXECUTE}) == gl.EPIC_BRIEF_STAGES


def test_the_covered_epic_is_the_nearest_epic_or_release(tmp_path: Path) -> None:
    _world(tmp_path)
    _, items, leaf = _load(tmp_path)
    assert gl.covered_epic(items, leaf).path == INNER  # type: ignore[union-attr]
    outer = next(i for i in items if i.path == OUTER)
    assert gl.covered_epic(items, outer) is None


def test_entries_keep_ledger_order_and_render_the_answer(tmp_path: Path) -> None:
    _item(tmp_path, LEAF)
    _ledger(tmp_path, LEAF, _entry(2, "Second?") + _entry(1, "First?", answer="Done.\n\n**Rationale:** r."))
    root, items, leaf = _load(tmp_path, LEAF)
    got, _ = gl.ledger_candidates(root, items, leaf, stage="plan", count=_count)
    assert [c.entry.id for c in got] == ["D-002", "D-001"]
    assert got[1].entry.text == "- **D-001** First? **Answer:** Done."
    assert got[0].stream == "ledger" and got[0].entry.kind == "ledger"
    assert got[0].group == f"### [T {LEAF}](/{LEAF}/references/00-decisions.md)"


@pytest.mark.parametrize(
    ("affects", "expected"),
    [
        (None, True),
        (LEAF, True),
        (f"/{LEAF}.md", True),
        ("feature-l", True),
        (" feature-l.md ", True),
        ("work/feature-l", True),  # its path before it moved under the epic
        ("feature-other", False),
        ("feature-l-two", False),
        ("my-feature-l", False),
        ("feature-other, work/feature-l", True),
    ],
)
def test_a_decision_applies_when_unscoped_or_ending_in_the_item_name(
    tmp_path: Path, affects: str | None, expected: bool
) -> None:
    _item(tmp_path, LEAF)
    _, _, leaf = _load(tmp_path, LEAF)
    decision = parse("# D\n\n" + _entry(1, "Q?", affects=affects)).entries[0]
    assert gl.applies(decision, leaf) is expected


def test_only_answered_applicable_decisions_are_sent_and_missing_answers_count_when_they_apply(tmp_path: Path) -> None:
    _item(tmp_path, LEAF)
    _ledger(
        tmp_path,
        LEAF,
        _entry(1, "Open?", status="open")
        + _entry(2, "Assumed?", status="assumed")
        + _entry(3, "Superseded?", status="superseded")
        + _entry(4, "Other item?", affects="feature-other")
        + _entry(5, "Other, no answer?", affects="feature-other", answer=None)
        + _entry(6, "Mine, no answer?", affects="feature-l", answer=None)
        + _entry(7, "Mine?", affects="feature-l"),
    )
    root, items, leaf = _load(tmp_path, LEAF)
    got, warnings = gl.ledger_candidates(root, items, leaf, stage="plan", count=_count)
    assert [c.entry.id for c in got] == ["D-007"]
    assert warnings == (gl.MISSING_ANSWER_WARNING.format(count=1),)


def test_an_item_sharing_affects_contributes_nothing(tmp_path: Path) -> None:
    _item(tmp_path, "work/feature-a")
    _item(tmp_path, "work/feature-b")
    _ledger(tmp_path, "work/feature-b", _entry(1, "B?"))
    root, items, leaf = _load(tmp_path, "work/feature-a")
    assert gl.ledger_candidates(root, items, leaf, stage="plan", count=_count) == ([], ())


def test_an_absent_ledger_is_not_a_failure(tmp_path: Path) -> None:
    _item(tmp_path, LEAF)
    root, items, leaf = _load(tmp_path, LEAF)
    assert gl.ledger_candidates(root, items, leaf, stage="finish", count=_count) == ([], ())


def test_an_unreadable_ledger_beside_a_good_one_drops_only_itself(tmp_path: Path) -> None:
    _world(tmp_path)
    bad = _ledger(tmp_path, PARENT, "")
    bad.unlink()
    bad.mkdir()
    root, items, leaf = _load(tmp_path)
    got, warnings = gl.ledger_candidates(root, items, leaf, stage="plan", count=_count)
    assert [c.entry.path for c in got] == [
        f"/{LEAF}/references/00-decisions.md",
        f"/{OUTER}/references/00-decisions.md",
    ]
    assert len(warnings) == 1
    assert warnings[0].startswith(f"decision ledger /{PARENT}/references/00-decisions.md unreadable: ")
    assert warnings[0].endswith("; its decisions skipped")


def test_a_malformed_entry_surfaces_the_parser_warning_with_its_ledger(tmp_path: Path) -> None:
    _item(tmp_path, LEAF)
    _ledger(tmp_path, LEAF, _entry(1, "Typo?", status="answerd") + _entry(2, "Fine?"))
    root, items, leaf = _load(tmp_path, LEAF)
    got, warnings = gl.ledger_candidates(root, items, leaf, stage="plan", count=_count)
    assert [c.entry.id for c in got] == ["D-002"]
    assert len(warnings) == 1
    assert warnings[0].startswith(f"decision ledger /{LEAF}/references/00-decisions.md: D-001: invalid status")


def test_a_large_ledger_part_is_sent_whole_with_one_warning(tmp_path: Path) -> None:
    _item(tmp_path, LEAF)
    long_answer = " ".join(["word"] * 1500)
    _ledger(tmp_path, LEAF, "".join(_entry(n, f"Q{n}?", answer=long_answer) for n in range(1, 4)))
    root, items, leaf = _load(tmp_path, LEAF)
    got, warnings = gl.ledger_candidates(root, items, leaf, stage="plan", count=_count)
    assert len(got) == 3
    total = _count(got[0].group) + sum(c.entry.tokens or 0 for c in got)
    assert total > gl.LEDGER_SOFT_CAP
    assert warnings == (gl.LEDGER_SOFT_CAP_WARNING.format(tokens=total, cap=gl.LEDGER_SOFT_CAP),)


def test_a_ledger_part_under_the_cap_raises_nothing(tmp_path: Path) -> None:
    _item(tmp_path, LEAF)
    _ledger(tmp_path, LEAF, _entry(1, "Q?", answer=" ".join(["word"] * 1000)))
    root, items, leaf = _load(tmp_path, LEAF)
    assert gl.ledger_candidates(root, items, leaf, stage="plan", count=_count)[1] == ()


def test_the_size_check_is_skipped_when_counts_are_unknown(tmp_path: Path) -> None:
    _item(tmp_path, LEAF)
    long_answer = " ".join(["word"] * 1500)
    _ledger(tmp_path, LEAF, "".join(_entry(n, f"Q{n}?", answer=long_answer) for n in range(1, 4)))
    root, items, leaf = _load(tmp_path, LEAF)
    got, warnings = gl.ledger_candidates(root, items, leaf, stage="plan", count=lambda text: None)
    assert len(got) == 3 and {c.entry.tokens for c in got} == {None}
    assert warnings == ()


def test_the_ledger_cap_is_its_own_constant() -> None:
    assert gl.LEDGER_SOFT_CAP == 4000
