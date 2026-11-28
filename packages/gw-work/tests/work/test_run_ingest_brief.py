"""`run_ingest_brief`: the read-only brief for one whole-item ingest -- the
manifest of a top-level terminal tree, its origin, any merge-target Source
page and per-file word counts. Refusals are data, never exceptions."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from gw_kernel import apply_init, plan_init
from gw_work import ingest_brief
from gw_work.ingest_brief import normalize_item_argument, refusal_for, run_ingest_brief

TODAY = date(2026, 8, 30)

_ITEM = """---
type: {type}
title: {slug}
description: d
status: stable
work_status: {work_status}
phase: {phase}
effort: small
opened: 2026-08-01
updated: 2026-08-02
affects:
- packages/a
---

## Summary
d

## Plan

| Action | Done when | Rationale |
| --- | --- | --- |
"""

_SOURCE_PAGE = """---
type: Source
title: Source for {slug}
description: d
source_kind: work-item
source_path: {slug}.md
origin: {origin}
ingested: 2026-08-12
---

# Source for {slug}
"""


def _workspace(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    layout = apply_init(plan_init(repo / ".works", today=TODAY, topic="Work")).layout
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    return layout


def _write_item(
    layout,
    item_path: str,
    *,
    work_status: str = "resolved",
    type: str = "Bug",
    artifacts: dict[str, str] | None = None,
) -> None:
    slug = item_path.rsplit("/", 1)[-1]
    phase = "done" if work_status == "resolved" else ("null" if work_status in {"wontfix", "superseded"} else "plan")
    page = layout.bundle_dir / f"{item_path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_ITEM.format(type=type, slug=slug, work_status=work_status, phase=phase), encoding="utf-8")
    for name, text in (artifacts if artifacts is not None else {"01-design.md": "# spec\n"}).items():
        artifact = layout.bundle_dir / item_path / "references" / name
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(text, encoding="utf-8")


def _write_source(layout, slug: str, origin: str) -> str:
    page = layout.bundle_dir / "sources" / f"2026-08-{slug}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_SOURCE_PAGE.format(slug=slug, origin=origin), encoding="utf-8")
    return f"sources/2026-08-{slug}.md"


def _epic(layout, *, root_status: str = "resolved", child_status: str = "resolved") -> None:
    _write_item(layout, "work/epic-x", work_status=root_status, type="Epic")
    _write_item(layout, "work/epic-x/children/bug-c", work_status=child_status)


def test_a_resolved_leaf_briefs_with_its_artifacts(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a", artifacts={"01-design.md": "# spec\n", "02-plan.md": "# plan\n"})

    brief = run_ingest_brief(layout, "work/bug-a", today=TODAY)

    assert brief.refusal is None
    assert brief.detail is None
    assert brief.requested == "work/bug-a"
    assert brief.path == "work/bug-a"
    assert brief.root == "work/bug-a"
    assert brief.origin == "work/bug-a"
    assert brief.existing_source is None
    assert brief.suggested_summary_path == "sources/2026-08-bug-a.md"
    assert brief.open_paths == ()
    assert brief.manifest is not None
    assert brief.manifest.path == "work/bug-a"
    assert [artifact.source_id for artifact in brief.manifest.artifacts] == ["design", "plan"]


def test_a_child_refuses_not_top_level_naming_the_root(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _epic(layout)

    brief = run_ingest_brief(layout, "work/epic-x/children/bug-c", today=TODAY)

    assert brief.refusal == "not-top-level"
    assert brief.root == "work/epic-x"
    assert brief.detail is not None and "work/epic-x" in brief.detail
    assert brief.manifest is None
    assert brief.origin is None


def test_a_nonterminal_root_refuses_not_terminal(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a", work_status="open")

    brief = run_ingest_brief(layout, "work/bug-a", today=TODAY)

    assert brief.refusal == "not-terminal"
    assert brief.root == "work/bug-a"
    assert brief.manifest is None


def test_a_resolved_root_with_an_open_child_refuses_descendants_open(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _epic(layout, child_status="open")

    brief = run_ingest_brief(layout, "work/epic-x", today=TODAY)

    assert brief.refusal == "descendants-open"
    assert brief.open_paths == ("work/epic-x/children/bug-c",)
    assert brief.detail is not None and "work/epic-x/children/bug-c" in brief.detail


def test_an_archived_root_with_an_open_child_still_refuses_descendants_open(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/_archive/epic-x", type="Epic")
    _write_item(layout, "work/_archive/epic-x/children/bug-c", work_status="open")

    brief = run_ingest_brief(layout, "work/_archive/epic-x", today=TODAY)

    assert brief.refusal == "descendants-open"
    assert brief.open_paths == ("work/_archive/epic-x/children/bug-c",)


def test_a_wontfix_root_with_no_resolved_descendant_refuses_nothing_resolved(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _epic(layout, root_status="wontfix", child_status="superseded")

    brief = run_ingest_brief(layout, "work/epic-x", today=TODAY)

    assert brief.refusal == "nothing-resolved"
    assert brief.manifest is None


def test_a_wontfix_leaf_refuses_nothing_resolved(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a", work_status="wontfix")

    assert run_ingest_brief(layout, "work/bug-a", today=TODAY).refusal == "nothing-resolved"


def test_a_wontfix_root_with_a_resolved_child_is_allowed(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _epic(layout, root_status="wontfix", child_status="resolved")

    brief = run_ingest_brief(layout, "work/epic-x", today=TODAY)

    assert brief.refusal is None
    assert brief.manifest is not None
    assert [child.path for child in brief.manifest.children] == ["work/epic-x/children/bug-c"]


def test_unknown_item_refuses(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)

    brief = run_ingest_brief(layout, "work/bug-missing", today=TODAY)

    assert brief.refusal == "unknown-item"
    assert brief.path == "work/bug-missing"
    assert brief.root is None
    assert brief.manifest is None
    assert brief.word_counts == {}


def test_a_non_item_argument_refuses_unknown_item(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)

    brief = run_ingest_brief(layout, "docs/reference/x.md", today=TODAY)

    assert brief.refusal == "unknown-item"
    assert brief.requested == "docs/reference/x.md"
    assert brief.path is None


@pytest.mark.parametrize(
    "argument", ["okf/work/bug-a.md", "/work/bug-a", "work/bug-a.md", "work/bug-a", " work/bug-a "]
)
def test_argument_forms_normalize(tmp_path: Path, argument: str) -> None:
    assert normalize_item_argument(argument) == "work/bug-a"
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")

    brief = run_ingest_brief(layout, argument, today=TODAY)

    assert brief.requested == argument
    assert brief.path == "work/bug-a"
    assert brief.refusal is None


def test_archived_root_has_the_live_origin(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/_archive/bug-a")

    brief = run_ingest_brief(layout, "work/_archive/bug-a", today=TODAY)

    assert brief.refusal is None
    assert brief.root == "work/_archive/bug-a"
    assert brief.origin == "work/bug-a"
    assert brief.suggested_summary_path == "sources/2026-08-bug-a.md"


def test_existing_item_origin_source_sets_merge_mode(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/_archive/bug-a")
    page = _write_source(layout, "bug-a", "work/bug-a")

    brief = run_ingest_brief(layout, "work/_archive/bug-a", today=TODAY)

    assert brief.existing_source == page


def test_legacy_design_origin_source_is_not_a_merge_target(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    _write_source(layout, "bug-a", "work/bug-a/references/01-design.md")

    brief = run_ingest_brief(layout, "work/bug-a", today=TODAY)

    assert brief.refusal is None
    assert brief.existing_source is None


def test_word_counts_cover_every_listed_artifact_and_page(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(
        layout,
        "work/epic-x",
        type="Epic",
        artifacts={"01-design.md": "one two three\n", "00-decisions.md": "a b\n", "01-design-transcript.jsonl": "x"},
    )
    _write_item(layout, "work/epic-x/children/bug-c", artifacts={"02-plan.md": "four five six seven\n"})

    brief = run_ingest_brief(layout, "work/epic-x", today=TODAY)

    assert brief.manifest is not None
    expected = {node.page for node in brief.manifest.walk()} | {
        artifact.ref.rel for node in brief.manifest.walk() for artifact in node.artifacts
    }
    assert set(brief.word_counts) == expected
    assert brief.word_counts["work/epic-x/references/01-design.md"] == 3
    assert brief.word_counts["work/epic-x/references/00-decisions.md"] == 2
    assert brief.word_counts["work/epic-x/children/bug-c/references/02-plan.md"] == 4
    page = (layout.bundle_dir / "work/epic-x.md").read_text(encoding="utf-8")
    assert brief.word_counts["work/epic-x.md"] == len(page.split())


def _snapshot(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def test_brief_writes_nothing(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _epic(layout)
    before = _snapshot(layout.bundle_dir)

    first = run_ingest_brief(layout, "work/epic-x", today=TODAY)
    second = run_ingest_brief(layout, "work/epic-x", today=TODAY)

    assert _snapshot(layout.bundle_dir) == before
    assert first == second


def test_refusal_for_is_source_free(tmp_path: Path) -> None:
    """The queue reuses the decision over a bare snapshot; no Source state enters it."""
    from gw_kernel.read_session import open_read_session

    layout = _workspace(tmp_path)
    _epic(layout)
    with open_read_session(layout) as session:
        snapshot = session.work_snapshot()

    assert refusal_for(snapshot, "work/epic-x") == (None, None, ())
    refusal, detail, open_paths = refusal_for(snapshot, "work/epic-x/children/bug-c")
    assert refusal == "not-top-level" and detail is not None and open_paths == ()
    assert refusal_for(snapshot, "work/nope")[0] == "unknown-item"


def test_the_package_exports_run_ingest_brief() -> None:
    import gw_work

    assert gw_work.run_ingest_brief is ingest_brief.run_ingest_brief
    assert gw_work.IngestBrief is ingest_brief.IngestBrief


def test_an_archived_root_resolves_from_its_archive_free_path(tmp_path: Path) -> None:
    """The archive-free form is the `origin` identity users type; it finds the archived item."""
    layout = _workspace(tmp_path)
    _write_item(layout, "work/_archive/epic-x", type="Epic")
    _write_item(layout, "work/_archive/epic-x/children/bug-c")

    brief = run_ingest_brief(layout, "work/epic-x", today=TODAY)

    assert brief.refusal is None
    assert brief.requested == "work/epic-x"
    assert brief.path == "work/_archive/epic-x"
    assert brief.root == "work/_archive/epic-x"
    assert brief.origin == "work/epic-x"
    assert brief.manifest is not None and brief.manifest.path == "work/_archive/epic-x"


@pytest.mark.parametrize("argument", ["work/epic-x/children/bug-c", "work/_archive/epic-x/children/bug-c"])
def test_an_archived_child_refuses_not_top_level_naming_the_archived_root(tmp_path: Path, argument: str) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/_archive/epic-x", type="Epic")
    _write_item(layout, "work/_archive/epic-x/children/bug-c")

    brief = run_ingest_brief(layout, argument, today=TODAY)

    assert brief.refusal == "not-top-level"
    assert brief.path == "work/_archive/epic-x/children/bug-c"
    assert brief.root == "work/_archive/epic-x"
    assert brief.detail is not None and "work/_archive/epic-x" in brief.detail


def test_a_live_item_wins_over_its_archived_namesake(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    _write_item(layout, "work/_archive/bug-a")

    assert run_ingest_brief(layout, "work/bug-a", today=TODAY).path == "work/bug-a"


def test_a_missing_item_with_no_archived_namesake_stays_unknown(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)

    brief = run_ingest_brief(layout, "work/epic-x/children/bug-c", today=TODAY)

    assert brief.refusal == "unknown-item"
    assert brief.path == "work/epic-x/children/bug-c"


def test_the_bundle_prefix_follows_the_configured_bundle_dir() -> None:
    assert normalize_item_argument("kb/work/bug-a.md", bundle_dir_name="kb") == "work/bug-a"
    assert normalize_item_argument("okf/work/bug-a.md", bundle_dir_name="kb") == "okf/work/bug-a"
    assert normalize_item_argument("okf/work/bug-a.md") == "work/bug-a"


def test_a_suggested_path_held_by_another_page_is_suffixed(tmp_path: Path) -> None:
    """A legacy Source on the suggested path is never overwritten or merged into."""
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    legacy = layout.bundle_dir / "sources" / "2026-08-bug-a.md"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(_SOURCE_PAGE.format(slug="bug-a", origin="work/bug-a/references/01-design.md"), encoding="utf-8")
    (layout.bundle_dir / "sources" / "2026-08-bug-a-2.md").write_text("x\n", encoding="utf-8")

    brief = run_ingest_brief(layout, "work/bug-a", today=TODAY)

    assert brief.existing_source is None
    assert brief.suggested_summary_path == "sources/2026-08-bug-a-3.md"


def test_the_suggested_path_of_the_existing_source_is_kept(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    page = _write_source(layout, "bug-a", "work/bug-a")

    brief = run_ingest_brief(layout, "work/bug-a", today=TODAY)

    assert brief.existing_source == page
    assert brief.suggested_summary_path == "sources/2026-08-bug-a.md"
