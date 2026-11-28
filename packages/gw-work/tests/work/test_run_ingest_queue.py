"""`run_ingest_queue`: top-level terminal items whose tree has no matching
ingested `Source` page. Read-only, and derived — nothing is stored."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from gw_kernel import apply_init, plan_init
from gw_work import commands as work

TODAY = date(2026, 8, 30)

_ITEM = """---
type: Bug
title: {slug}
description: d
status: stable
work_status: {work_status}
phase: done
effort: small
opened: 2026-08-01
updated: 2026-08-02
affects:
- packages/a
sources:
  - id: design
    resource: {resource}
    title: Design
---

## Summary
d

## Plan

| Action | Done when | Rationale |
| --- | --- | --- |
"""

_ITEM_NO_DESIGN = """---
type: Bug
title: {slug}
description: d
status: stable
work_status: resolved
phase: done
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
title: Design for {slug}
description: d
source_kind: doc
source_path: sources/references/2026-08-{slug}.md
origin: {origin}
ingested: 2026-08-12
---

# Design for {slug}
"""


def _workspace(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    layout = apply_init(plan_init(repo / ".works", today=TODAY, topic="Work")).layout
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    return layout


def _write_item(layout, item_path: str, *, work_status: str = "resolved") -> str:
    slug = item_path.rsplit("/", 1)[-1]
    resource = f"/{item_path}/references/01-design.md"
    page = layout.bundle_dir / f"{item_path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_ITEM.format(slug=slug, work_status=work_status, resource=resource), encoding="utf-8")
    artifact = layout.bundle_dir / item_path / "references" / "01-design.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("# spec\n", encoding="utf-8")
    return resource


def _write_source(layout, slug: str, origin: str) -> None:
    page = layout.bundle_dir / "sources" / f"2026-08-{slug}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_SOURCE_PAGE.format(slug=slug, origin=origin), encoding="utf-8")


def test_a_terminal_item_with_an_uningested_tree_is_queued(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")

    report = work.run_ingest_queue(layout)

    assert [entry.path for entry in report.pending] == ["work/bug-a"]
    assert report.pending[0].work_status == "resolved"
    assert report.pending[0].resource == "/work/bug-a.md"
    assert report.pending[0].origin == "work/bug-a"
    assert report.pending[0].refusal is None


def test_a_matching_source_page_clears_the_item(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    _write_source(layout, "bug-a", str(layout.bundle_dir / "work/bug-a"))

    assert work.run_ingest_queue(layout).pending == ()


def test_a_legacy_design_origin_clears_the_root(tmp_path: Path) -> None:
    """A Source ingested under the old scheme, keyed on the design file, still counts."""
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    _write_source(layout, "bug-a", str(layout.bundle_dir / "work/bug-a/references/01-design.md"))

    assert work.run_ingest_queue(layout).pending == ()


def test_an_archived_lane_origin_still_clears_the_item(tmp_path: Path) -> None:
    """The proof survives the archive move in either direction."""
    layout = _workspace(tmp_path)
    _write_item(layout, "work/_archive/bug-a")
    _write_item(layout, "work/_archive/bug-b")
    _write_source(layout, "bug-a", str(layout.bundle_dir / "work/bug-a"))
    _write_source(layout, "bug-b", str(layout.bundle_dir / "work/bug-b/references/01-design.md"))

    assert work.run_ingest_queue(layout).pending == ()


def test_an_archived_root_reports_its_archived_page(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/_archive/bug-a")

    [entry] = work.run_ingest_queue(layout).pending
    assert (entry.path, entry.resource, entry.origin) == (
        "work/_archive/bug-a",
        "/work/_archive/bug-a.md",
        "work/bug-a",
    )


def test_a_source_page_without_an_origin_never_clears_anything(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    page = layout.bundle_dir / "sources" / "2026-08-bug-a.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "---\ntype: Source\ntitle: T\ndescription: d\nsource_kind: doc\n"
        "source_path: sources/references/2026-08-bug-a.md\ningested: 2026-08-12\n---\n\n# T\n",
        encoding="utf-8",
    )

    assert [entry.path for entry in work.run_ingest_queue(layout).pending] == ["work/bug-a"]


def test_an_item_with_no_design_source_is_still_queued_when_resolved(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    page = layout.bundle_dir / "work" / "bug-b.md"
    page.write_text(_ITEM_NO_DESIGN.format(slug="bug-b"), encoding="utf-8")

    assert [entry.path for entry in work.run_ingest_queue(layout).pending] == ["work/bug-b"]


def test_a_nonterminal_item_is_never_queued(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a", work_status="open")

    assert work.run_ingest_queue(layout).pending == ()


def test_a_child_is_never_queued(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/epic-a")
    _write_item(layout, "work/epic-a/children/bug-b")
    _write_item(layout, "work/_archive/epic-c")
    _write_item(layout, "work/_archive/epic-c/children/bug-d")

    assert [entry.path for entry in work.run_ingest_queue(layout).pending] == [
        "work/_archive/epic-c",
        "work/epic-a",
    ]


def test_a_discarded_root_is_queued_only_with_a_resolved_descendant(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a", work_status="wontfix")
    _write_item(layout, "work/bug-c", work_status="superseded")
    _write_item(layout, "work/epic-d", work_status="wontfix")
    _write_item(layout, "work/epic-d/children/bug-e", work_status="wontfix")
    _write_item(layout, "work/epic-d/children/bug-e/children/bug-f")
    _write_item(layout, "work/epic-g", work_status="superseded")
    _write_item(layout, "work/epic-g/children/bug-h", work_status="wontfix")

    report = work.run_ingest_queue(layout)

    assert [(entry.path, entry.work_status) for entry in report.pending] == [("work/epic-d", "wontfix")]


def test_a_root_with_an_open_descendant_is_queued_with_its_refusal(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/epic-a")
    _write_item(layout, "work/epic-a/children/bug-b", work_status="open")
    _write_item(layout, "work/epic-c", work_status="wontfix")
    _write_item(layout, "work/epic-c/children/bug-d", work_status="open")

    [entry] = work.run_ingest_queue(layout).pending
    assert (entry.path, entry.refusal) == ("work/epic-a", "descendants-open")


def _snapshot(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def test_the_queue_writes_nothing_and_is_idempotent(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    before = _snapshot(layout.bundle_dir)

    first = work.run_ingest_queue(layout)
    second = work.run_ingest_queue(layout)

    assert _snapshot(layout.bundle_dir) == before
    assert first == second


def test_non_string_origin_is_ignored(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    sources = layout.bundle_dir / "sources"
    sources.mkdir(parents=True, exist_ok=True)
    (sources / "2026-09-dated.md").write_text(
        "---\ntype: Source\ntitle: D\norigin: 2026-09-01\n---\n", encoding="utf-8", newline="\n"
    )
    (sources / "2026-09-listy.md").write_text(
        "---\ntype: Source\ntitle: L\norigin: [a, b]\n---\n", encoding="utf-8", newline="\n"
    )
    assert [entry.path for entry in work.run_ingest_queue(layout).pending] == ["work/bug-a"]


def test_origin_rows_only_accept_source_concepts_with_nonempty_text(tmp_path: Path) -> None:
    from dataclasses import replace

    from gw_kernel.read_session import open_read_session

    layout = _workspace(tmp_path)
    _write_item(layout, "work/bug-a")
    _write_source(layout, "matched", "work/_archive/bug-a/references/01-design.md")
    (layout.bundle_dir / "index.md").write_text(
        "---\ntype: Source\ntitle: Index\norigin: https://ignored.example\n---\n", encoding="utf-8", newline="\n"
    )
    for name, origin in (("empty", "''"), ("list", "[a, b]"), ("int", "123"), ("bool", "true")):
        _write_source(layout, name, origin)
    with open_read_session(layout) as session:
        rows = session.members()
        source = session.member("sources/2026-08-matched.md")
    assert source is not None
    assert work._ingested_origins((*rows, replace(source, fm=None)), layout.bundle_dir) == frozenset(
        {"work/bug-a/references/01-design.md"}
    )
