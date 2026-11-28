"""Canonical work archive composition with work-before-wiki ordering."""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import gw_work
import pytest
from code_wiki_okf.config import Config, StateGateConfig
from gw_kernel import apply_init, plan_init
from gw_kernel.testing.transactions import git as _git
from gw_kernel.testing.transactions import init_git as _init_git
from gw_kernel.workspace import provenance
from gw_kernel.workspace.bundle import load_workspace_bundle
from gw_kernel.workspace.commits import CommitOutcome
from gw_kernel.workspace.errors import WorkspaceError
from gw_work.archive import commands as archive
from okf_ext.bundle import SCHEMA_DIRNAME
from okf_ext.moves import Stranded
from okf_ext.schemas import load_schemas, schema_rule
from okf_io import load, load_bundle, validate
from work_tracker_okf.archive import plan_archive
from work_tracker_okf.items import ARCHIVE_IGNORE, load_items

TODAY = date(2026, 8, 23)
DONE = "work/feature-done"
OPEN = "work/feature-open"


def _layout(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "packages/a").mkdir(parents=True)
    layout = apply_init(plan_init(repo / ".works", today=TODAY, topic="Archive")).layout
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    return layout


def _write(layout, path: str, *, work_status: str, phase: str) -> None:
    page = layout.bundle_dir / f"{path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: Feature\ntitle: {path}\ndescription: d\nstatus: stable\n"
        f"work_status: {work_status}\nphase: {phase}\neffort: medium\nopened: 2026-08-01\n"
        "updated: 2026-08-01\naffects:\n- packages/a\n---\n\n## Summary\nd\n\n## Plan\n\n"
        "| Action | Done when | Rationale |\n| --- | --- | --- |\n",
        encoding="utf-8",
    )


def _workspace(tmp_path: Path):
    layout = _layout(tmp_path)
    _write(layout, DONE, work_status="resolved", phase="done")
    _write(layout, OPEN, work_status="open", phase="execute")
    return layout


def _workspace_with_referring_log(tmp_path: Path):
    """Like `_workspace`, but `log.md` already carries an OKF markdown link
    into `DONE` -- the trigger for `work/bug-archive-duplicate-log-write`:
    reference repair plans its own `log.md` write, which the archive-entry
    append must chain onto rather than duplicate."""
    layout = _workspace(tmp_path)
    log_path = layout.bundle_dir / "log.md"
    log_path.write_text(
        log_path.read_text(encoding="utf-8") + f"- filed [{DONE}]({DONE}.md)\n",
        encoding="utf-8",
    )
    return layout


def _snapshot(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _wiki_workspace(tmp_path: Path, *, log_links_page: bool):
    layout = _layout(tmp_path)
    sources = layout.bundle_dir / "sources"
    sources.mkdir(parents=True, exist_ok=True)
    (sources / "one.md").write_text(
        "---\ntype: Source\ntitle: One\ndescription: d\n---\n\nbody\n", encoding="utf-8", newline=""
    )
    if log_links_page:
        log = layout.bundle_dir / "log.md"
        log.write_text(
            log.read_text(encoding="utf-8") + "\n## [2026-08-22] ingest\n- ingested [one](sources/one.md)\n",
            encoding="utf-8",
            newline="",
        )
    return layout


@pytest.mark.parametrize("log_links_page", (False, True))
def test_wiki_only_archive_keeps_its_log_entry(tmp_path: Path, log_links_page: bool) -> None:
    """The wiki half's referrer rewrite of log.md must not erase the archive entry."""
    layout = _wiki_workspace(tmp_path, log_links_page=log_links_page)

    run = archive.run_archive(layout, (), ["sources/one"], today=TODAY, dry_run=False)

    assert run.ok and run.wiki is not None and run.wiki.ok
    assert run.logged == "archived wiki sources/one"
    log = (layout.bundle_dir / "log.md").read_text(encoding="utf-8")
    assert log.count("- archived wiki sources/one") == 1
    if log_links_page:
        assert "[one](sources/_archive/one.md)" in log


def test_wiki_only_dry_run_reports_the_entry_and_writes_nothing(tmp_path: Path) -> None:
    layout = _wiki_workspace(tmp_path, log_links_page=True)
    before = _snapshot(layout.bundle_dir)

    run = archive.run_archive(layout, (), ["sources/one"], today=TODAY, dry_run=True)

    assert run.logged == "archived wiki sources/one"
    assert _snapshot(layout.bundle_dir) == before


def test_wiki_only_archive_leaves_an_invalid_pointer_alone(tmp_path: Path) -> None:
    """An empty work-root set must not trigger clear_active_work's invalid-pointer delete."""
    layout = _wiki_workspace(tmp_path, log_links_page=False)
    pointer = layout.cache_dir / provenance.ACTIVE_WORK_FILENAME
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(json.dumps({"path": "not-a-path-native-id"}), encoding="utf-8", newline="")

    run = archive.run_archive(layout, (), ["sources/one"], today=TODAY, dry_run=False)

    assert run.pointer_cleared is False
    assert pointer.exists()


def test_work_archive_still_clears_an_invalid_pointer(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    pointer = layout.cache_dir / provenance.ACTIVE_WORK_FILENAME
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(json.dumps({"path": "not-a-path-native-id"}), encoding="utf-8", newline="")

    run = archive.run_archive(layout, [DONE], today=TODAY, dry_run=False)

    assert run.pointer_cleared is True
    assert not pointer.exists()


def test_dry_run_plans_full_canonical_path_mapping(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    provenance.write_active_work(layout, DONE, "finish", updated=TODAY.isoformat())
    before_bundle = _snapshot(layout.bundle_dir)
    before_pointer = (layout.cache_dir / provenance.ACTIVE_WORK_FILENAME).read_bytes()
    result = archive.run_archive(layout, today=TODAY)
    assert result.plan.path_mapping == {DONE: "work/_archive/feature-done"}
    assert result.result is None
    assert result.logged == f"archived {DONE}", "preview reports the same message apply would log"
    assert _snapshot(layout.bundle_dir) == before_bundle
    assert (layout.cache_dir / provenance.ACTIVE_WORK_FILENAME).read_bytes() == before_pointer


def test_live_work_archive_goes_through_journal_and_clears_path_pointer(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    provenance.write_active_work(layout, DONE, "finish", updated=TODAY.isoformat())
    result = archive.run_archive(layout, today=TODAY, dry_run=False)
    assert result.result is not None and result.result.ok
    assert result.result.journal.is_file()
    assert (layout.bundle_dir / "work/_archive/feature-done.md").is_file()
    assert result.pointer_cleared is True
    assert result.logged == f"archived {DONE}"


def test_archive_composes_log_entry_write_with_reference_repair(tmp_path: Path) -> None:
    """`work/bug-archive-duplicate-log-write`: when `log.md` links into the
    archived item, reference repair already plans a `log.md` write; the
    archive-entry append must chain onto it instead of layering a second,
    independently-sourced write for the same member -- which trips the
    transaction layer's duplicate-target guard and refuses the whole apply."""
    layout = _workspace_with_referring_log(tmp_path)
    result = archive.run_archive(layout, today=TODAY, dry_run=False)
    assert result.result is not None and result.result.ok, result.result.failures if result.result is not None else None
    log_text = (layout.bundle_dir / "log.md").read_text(encoding="utf-8")
    assert f"[{DONE}](work/_archive/feature-done.md)" in log_text, "reference repair survives"
    assert f"archived {DONE}" in log_text, "archive-entry append survives"


def test_dry_run_log_write_matches_the_write_actually_applied(tmp_path: Path) -> None:
    """Preview and apply must plan `log.md` identically -- the secondary
    defect from `work/bug-archive-duplicate-log-write`: `dry_run=True`
    returned before the archive-entry append, so a preview that reported
    `ok: true` could still refuse on apply."""
    layout = _workspace_with_referring_log(tmp_path)
    preview = archive.run_archive(layout, today=TODAY)
    previewed = next(write for write in preview.plan.writes if write.member == "log.md")
    result = archive.run_archive(layout, today=TODAY, dry_run=False)
    assert result.result is not None and result.result.ok, result.result.failures if result.result is not None else None
    assert (layout.bundle_dir / "log.md").read_bytes() == previewed.after


def test_archive_wide_lens_moves_item_owned_reference_bytes(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    attachment = layout.bundle_dir / f"{DONE}/references/evidence.txt"
    attachment.parent.mkdir(parents=True, exist_ok=True)
    attachment.write_bytes(b"opaque evidence\x00")
    preview = archive.run_archive(layout, paths=(DONE,), today=TODAY)
    assert any(move.source == f"{DONE}/references/evidence.txt" for move in preview.plan.moves)
    result = archive.run_archive(layout, paths=(DONE,), today=TODAY, dry_run=False)
    assert result.result is not None and result.result.ok
    assert (
        layout.bundle_dir / "work/_archive/feature-done/references/evidence.txt"
    ).read_bytes() == b"opaque evidence\x00"


def test_refused_work_preflight_blocks_wiki_apply(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    wiki = layout.bundle_dir / "adrs/example.md"
    wiki.parent.mkdir(parents=True)
    wiki.write_text("---\ntitle: Example\ndescription: d\nstatus: stable\n---\n", encoding="utf-8")
    result = archive.run_archive(
        layout,
        paths=(OPEN,),
        wiki_slugs=("adrs/example",),
        today=TODAY,
        dry_run=False,
    )
    assert not result.plan.ok
    assert result.result is None and result.wiki is None
    assert wiki.is_file()


def test_wiki_archive_starts_only_after_successful_work_transaction(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    wiki = layout.bundle_dir / "adrs/example.md"
    wiki.parent.mkdir(parents=True)
    wiki.write_text("---\ntitle: Example\ndescription: d\nstatus: stable\n---\n", encoding="utf-8")
    result = archive.run_archive(
        layout,
        paths=(DONE,),
        wiki_slugs=("adrs/example",),
        today=TODAY,
        dry_run=False,
    )
    assert result.result is not None and result.result.ok
    assert result.wiki is not None and result.wiki.archived == ("adrs/example",)
    assert (layout.bundle_dir / "adrs/_archive/example.md").is_file()


def test_mixed_archive_commits_work_then_wiki(tmp_path: Path) -> None:
    layout = apply_init(plan_init(tmp_path / "ws", today=TODAY, topic="Archive")).layout
    _write(layout, DONE, work_status="resolved", phase="done")
    wiki = layout.bundle_dir / "adrs/example.md"
    wiki.parent.mkdir(parents=True)
    wiki.write_text("---\ntitle: Example\ndescription: d\nstatus: stable\n---\n", encoding="utf-8")
    _init_git(layout.root)
    unrelated = layout.bundle_dir / "adrs/scratch.txt"
    unrelated.write_text("unrelated\n", encoding="utf-8", newline="\n")
    result = archive.run_archive(
        layout,
        paths=(DONE,),
        wiki_slugs=("adrs/example",),
        today=TODAY,
        dry_run=False,
    )
    assert result.result is not None and result.result.ok
    assert result.wiki is not None and result.wiki.ok
    assert result.wiki_commit is not None and result.wiki_commit.status == "committed"
    assert _git(layout.root, "log", "-2", "--format=%s").splitlines() == [
        "workspace: archive wiki adrs/example",
        "workspace: archive feature-done",
    ]
    assert _git(layout.root, "log", "-2", "--format=%b").strip() == ""
    expected_wiki_paths = {
        "okf/adrs/example.md",
        "okf/adrs/_archive/example.md",
        "okf/adrs/index.md",
        "okf/adrs/_archive/index.md",
    }
    assert {f"okf/{update.path}" for update in result.wiki.indexes if update.changed} == {
        "okf/adrs/index.md",
        "okf/adrs/_archive/index.md",
    }
    assert set(result.wiki_commit.paths) == expected_wiki_paths
    assert (
        set(_git(layout.root, "show", "--no-renames", "--name-only", "--format=", "HEAD").splitlines())
        == expected_wiki_paths
    )
    assert _git(layout.root, "status", "--porcelain", "--", "okf/work", "okf/adrs").splitlines() == [
        "?? okf/adrs/scratch.txt"
    ]


def test_mixed_archive_rejects_invalid_commit_config_before_either_apply(tmp_path: Path) -> None:
    layout = apply_init(plan_init(tmp_path / "ws", today=TODAY, topic="Archive")).layout
    _write(layout, DONE, work_status="resolved", phase="done")
    wiki = layout.bundle_dir / "adrs/example.md"
    wiki.parent.mkdir(parents=True)
    wiki.write_text("---\ntitle: Example\ndescription: d\nstatus: stable\n---\n", encoding="utf-8")
    before = _snapshot(layout.bundle_dir)
    dispatch = layout.root / "workflow.yaml"
    assert "workflow_config: workflow.yaml\n" in layout.manifest_path.read_text(encoding="utf-8")
    dispatch.write_text(
        "workflow:\n  workspace_commits: invalid\n" + dispatch.read_text(encoding="utf-8"),
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(WorkspaceError, match="workspace_commits"):
        archive.run_archive(layout, paths=(DONE,), wiki_slugs=("adrs/example",), today=TODAY, dry_run=False)
    assert _snapshot(layout.bundle_dir) == before


def test_wiki_commit_failure_is_reported_without_undoing_archive(tmp_path: Path, monkeypatch) -> None:
    layout = _wiki_workspace(tmp_path, log_links_page=False)
    monkeypatch.setattr(
        archive,
        "commit_pending",
        lambda _layout, commit: CommitOutcome("failed", None, commit.subject, (), "hook refused"),
    )
    run = archive.run_archive(layout, (), ["sources/one"], today=TODAY, dry_run=False)
    assert run.wiki is not None and run.wiki.ok
    assert run.wiki_commit is not None and run.wiki_commit.status == "failed"
    assert "workspace commit failed: hook refused" in archive.stranded_warnings(run)
    assert (layout.bundle_dir / "sources/_archive/one.md").is_file()


def test_cross_lane_touched_member_conflict_blocks_both_plans(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    wiki = layout.bundle_dir / "adrs/example.md"
    wiki.parent.mkdir(parents=True)
    wiki.write_text(
        "---\ntitle: Example\ndescription: d\nstatus: stable\n---\n\nSee [the item](../work/feature-done.md).\n",
        encoding="utf-8",
    )
    result = archive.run_archive(
        layout,
        paths=(DONE,),
        wiki_slugs=("adrs/example",),
        today=TODAY,
        dry_run=False,
    )
    assert result.conflict == ("adrs/example.md",)
    assert result.result is None and result.wiki is None
    assert (layout.bundle_dir / f"{DONE}.md").is_file()
    assert wiki.is_file()


def test_archive_remains_hoisted_at_package_root() -> None:
    assert gw_work.run_archive is archive.run_archive


def test_archive_stranded_warnings_are_projected_by_core() -> None:
    work = Stranded(member="work/citing.md", target="work/a.md", line=3)
    wiki = Stranded(member="docs/tutorials/citing.md", target="docs/tutorials/b.md", line=5)
    run = SimpleNamespace(
        plan=SimpleNamespace(move_plan=SimpleNamespace(stranded=(work,))),
        wiki_plan=SimpleNamespace(moves=SimpleNamespace(stranded=(wiki,))),
        wiki_commit=None,
    )

    warnings = archive.stranded_warnings(run)
    assert len(warnings) == 2
    assert warnings[0].startswith("work items: ! 1 inbound [[wikilink]] reference(s)")
    assert warnings[1].startswith("wiki pages: ! 1 inbound [[wikilink]] reference(s)")


def _split_layout(tmp_path: Path):
    vault = tmp_path / "vault"
    (vault / ".git").mkdir(parents=True)
    code = tmp_path / "code"
    (code / "packages/a").mkdir(parents=True)
    layout = apply_init(plan_init(vault / ".works", today=TODAY, topic="Split")).layout
    layout.manifest_path.write_text(
        f'version: 1\nworkflow_config: workflow.yaml\nrepositories:\n  "code":\n    path: {json.dumps(str(code))}\n',
        encoding="utf-8",
    )
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    return layout


def test_split_topology_archive_validates_against_the_declared_code_repo(tmp_path: Path) -> None:
    layout = _split_layout(tmp_path)
    _write(layout, DONE, work_status="resolved", phase="done")
    result = archive.run_archive(layout, today=TODAY, dry_run=False)
    assert result.result is not None
    assert result.result.ok, result.result.failures


def _write_referring(layout, path: str, *, work_status: str, phase: str, type_: str, refers_to: str) -> None:
    """Like `_write`, but for an item that stays active and links to *refers_to*.

    Archiving the linked target rewrites this item's body (a referrer edit),
    which keeps it in the mutation's postcondition `validate_paths` even
    though it was never itself archived -- the only way `targets.affects-missing`
    gets a chance to fire against a still-active item in the same archive run.
    """
    page = layout.bundle_dir / f"{path}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: {type_}\ntitle: {path}\ndescription: d\nstatus: stable\n"
        f"work_status: {work_status}\nphase: {phase}\neffort: medium\nopened: 2026-08-01\n"
        "updated: 2026-08-01\naffects:\n- packages/a\n---\n\n## Summary\nd\n\n## Plan\n\n"
        f"| Action | Done when | Rationale |\n| --- | --- | --- |\n\nSee [it]({refers_to}).\n",
        encoding="utf-8",
    )


def test_split_topology_archive_validates_referring_item_against_the_declared_code_repo(tmp_path: Path) -> None:
    """A single archived item is exempt from `targets.affects-missing` (an
    archived item is never `active()`), so the sibling test above cannot
    distinguish a correct `repo_root` from a wrong one. A still-active item
    that references the archived item gets a referrer-rewrite edit as part of
    the same archive plan, which keeps it in postcondition `validate_paths`
    -- this is the scenario that actually depends on `repo_root` resolving to
    the declared code repo rather than `layout.repo_root`'s `.git` walk-up
    (the vault, in a split topology)."""
    layout = _split_layout(tmp_path)
    _write(layout, DONE, work_status="resolved", phase="done")
    _write_referring(layout, OPEN, work_status="open", phase="execute", type_="Bug", refers_to="feature-done.md")
    result = archive.run_archive(layout, paths=(DONE,), today=TODAY, dry_run=False)
    assert result.result is not None
    assert result.result.ok, result.result.failures


def test_two_declared_repos_archive_validates_against_every_declared_repo(tmp_path: Path) -> None:
    """Two declared repositories no longer refuse: the referring item's
    `affects` resolves under the second repo, and the postcondition gate
    checks it against every declared root."""
    layout = _split_layout(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    code = tmp_path / "code"
    layout.manifest_path.write_text(
        "version: 1\nworkflow_config: workflow.yaml\nrepositories:\n"
        f'  "other":\n    path: {json.dumps(str(other))}\n'
        f'  "code":\n    path: {json.dumps(str(code))}\n',
        encoding="utf-8",
    )
    _write(layout, DONE, work_status="resolved", phase="done")
    _write_referring(layout, OPEN, work_status="open", phase="execute", type_="Bug", refers_to="feature-done.md")
    result = archive.run_archive(layout, paths=(DONE,), today=TODAY, dry_run=False)
    assert result.result is not None
    assert result.result.ok, result.result.failures


def _wiki_page(layout, member: str) -> None:
    page = layout.bundle_dir / f"{member}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "---\ntype: Explanation\ntitle: E\ndescription: d\n---\n\n## Summary\nd\n",
        encoding="utf-8",
    )


def test_a_wiki_page_archives_against_the_workspaces_own_declared_lanes(tmp_path: Path) -> None:
    """The lanes come from `.gw/schema/`, so a workspace archives against its
    own real layout rather than the installed package's assumption.

    The seeded fallback (`doc_wiki_okf.resources.seeded_schema_set`) declares
    `Explanation` at `docs/explanations/`, byte-identical to what
    `_layout`/`apply_init` writes into `.gw/schema/` -- reading either gives
    the same answer, so a test built on that stock layout alone cannot tell
    `_wiki_schema_set` apart from a version that always used the fallback. This
    test rewrites the workspace's own copy of `Explanation.schema.json` to
    declare `docs/rationale/` instead, a directory no seeded schema names, so
    only genuinely reading `.gw/schema/` -- not the package's fallback --
    archives the page to the right place.
    """
    layout = _layout(tmp_path)
    schema_path = layout.config_dir / SCHEMA_DIRNAME / "Explanation.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["x-okf-directory"] = "docs/rationale/"
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    _wiki_page(layout, "docs/rationale/foo")

    run = archive.run_archive(layout, (), ["docs/rationale/foo"], today=TODAY, dry_run=False)

    assert run.wiki_plan.tokens == ("docs/rationale/foo",)
    assert run.wiki is not None and run.wiki.ok
    assert (layout.bundle_dir / "docs/rationale/_archive/foo.md").is_file()


def test_the_lanes_fall_back_to_the_seeded_schemas_when_the_workspace_has_none(tmp_path: Path) -> None:
    """A pre-manifest legacy workspace uses bundle work declarations.

    With `.gw/schema` absent, wiki lane selection falls back to the package's
    seeded schemas. The live work postcondition gate accepts bundle declarations
    only for a genuine pre-manifest legacy layout; a configured workspace keeps
    its declaration identity even when its schema directory is missing.
    Copy the owned declarations into the bundle and remove the manifest to
    exercise both legacy behaviors without weakening the live archive check.
    """
    layout = _layout(tmp_path)
    _wiki_page(layout, "docs/explanations/foo")
    shutil.copytree(layout.config_dir / SCHEMA_DIRNAME, layout.bundle_dir / SCHEMA_DIRNAME)
    shutil.copytree(layout.config_dir / "sections", layout.bundle_dir / "sections")
    shutil.rmtree(layout.config_dir / SCHEMA_DIRNAME)
    layout.manifest_path.unlink()

    run = archive.run_archive(layout, (), ["docs/explanations/foo"], today=TODAY, dry_run=False)

    assert run.wiki_plan.tokens == ("docs/explanations/foo",)
    assert run.result is not None and run.result.ok
    assert run.wiki is not None and run.wiki.ok
    assert (layout.bundle_dir / "docs/explanations/_archive/foo.md").is_file()


def test_a_wiki_sweep_archives_a_drained_source(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    root = layout.bundle_dir
    (root / "adrs").mkdir(parents=True, exist_ok=True)
    (root / "adrs/a.md").write_text(
        "---\ntype: Adr\ntitle: A\ndescription: d\nstatus: accepted\ndecisions:\n  - id: D1\n    claim: One.\n"
        "sources:\n  - id: s\n    resource: /sources/2026-09-s.md\n---\n\n## Decision\nd\n",
        encoding="utf-8",
    )
    (root / "sources/references").mkdir(parents=True, exist_ok=True)
    (root / "sources/references/2026-09-s.md").write_text("m\n", encoding="utf-8")
    (root / "sources/2026-09-s.md").write_text(
        "---\ntype: Source\ntitle: S\ndescription: d\nsource_path: sources/references/2026-09-s.md\n"
        "drain:\n  - claim: 1\n    landed: [/adrs/a.md#D1]\n---\n\n## Key claims\n- One.\n\n"
        "## Where it's cited in this wiki\n- [A](/adrs/a.md)\n",
        encoding="utf-8",
    )

    run = archive.run_archive(layout, (), None, today=TODAY, dry_run=True)

    assert "sources/2026-09-s" in run.wiki_plan.tokens


def _lane_indexes(layout) -> dict[str, bytes]:
    return {
        "work/index.md": b"# Work\n\n- [Feature: d](feature-done.md) \xe2\x80\x94 resolved \xc2\xb7 done\n",
        "work/_archive/index.md": b"# Archive\n",
    }


def test_archive_leaves_lane_indexes_byte_identical(tmp_path: Path) -> None:
    layout = _workspace(tmp_path)
    for member, content in _lane_indexes(layout).items():
        path = layout.bundle_dir / member
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    result = archive.run_archive(layout, today=TODAY, dry_run=False)
    assert result.result is not None and result.result.ok
    for member, content in _lane_indexes(layout).items():
        assert (layout.bundle_dir / member).read_bytes() == content
    config = Config(
        graph_dir=layout.cache_dir / "graph",
        declarations_dir=layout.config_dir,
        repos=(),
        state_gate=StateGateConfig(enabled=False, branches=("main",)),
    )
    report = gw_work.commands.run_lint(layout, config, today=TODAY, path=None)
    by_path = {(f.code, f.path) for f in report.findings if f.code.startswith("structure.index-")}
    assert ("structure.index-entry-stale", "work/index.md") in by_path
    assert ("structure.index-entry-missing", "work/_archive/index.md") in by_path


def test_archive_moves_outdated_child_index_verbatim(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    epic = "work/epic-done"
    page = layout.bundle_dir / f"{epic}.md"
    _write(layout, epic, work_status="resolved", phase="done")
    page.write_text(page.read_text(encoding="utf-8").replace("type: Feature", "type: Epic"), encoding="utf-8")
    _write(layout, f"{epic}/children/feature-kid", work_status="resolved", phase="done")
    child_index = layout.bundle_dir / epic / "children/index.md"
    original = b"# Children\n\n- [Feature: kid](feature-kid.md) \xe2\x80\x94 open \xc2\xb7 design\n"
    child_index.write_bytes(original)
    result = archive.run_archive(layout, today=TODAY, dry_run=False)
    assert result.result is not None and result.result.ok, result.result
    assert (layout.bundle_dir / "work/_archive/epic-done/children/index.md").read_bytes() == original


def test_archiving_an_item_rebases_a_work_item_source_path(tmp_path: Path) -> None:
    """A `work-item` Source points `source_path` in place at its item's page;
    archiving the item must carry that pointer to `work/_archive/`, or the
    Source is left with a `schemas.unresolved-member`."""
    layout = _layout(tmp_path)
    _write(layout, "work/x", work_status="resolved", phase="done")
    source = layout.bundle_dir / "sources/2026-11-x.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "---\ntype: Source\ntitle: X\ndescription: d\nsource_kind: work-item\nsource_path: work/x.md\n"
        "origin: work/x\n---\n\n## Key claims\n- One.\n",
        encoding="utf-8",
        newline="",
    )

    preview = archive.run_archive(layout, ["work/x"], today=TODAY)
    assert preview.ok
    assert any(write.member == "sources/2026-11-x.md" for write in preview.plan.writes)
    assert "source_path: work/x.md" in source.read_text(encoding="utf-8"), "a dry run writes nothing"

    run = archive.run_archive(layout, ["work/x"], today=TODAY, dry_run=False)

    assert run.result is not None and run.result.ok, run.result.failures if run.result is not None else None
    fm = load(source).fm_data()
    assert fm["source_path"] == "work/_archive/x.md"
    assert fm["origin"] == "work/x"
    rule = schema_rule(load_schemas(layout.config_dir / SCHEMA_DIRNAME))
    report = validate(load_bundle(layout.bundle_dir), today=TODAY, extra_rules=(rule,))
    assert not [
        f for f in report.findings if f.code == "schemas.unresolved-member" and f.path == "sources/2026-11-x.md"
    ]


def test_a_rooted_source_path_rebases_alongside_reference_repair(tmp_path: Path) -> None:
    """A `/`-rooted `source_path` keeps its root, and a Source whose body also
    links the item gets one write carrying both the link repair and the
    `source_path` rewrite -- never two writes to the same member."""
    layout = _layout(tmp_path)
    _write(layout, "work/x", work_status="resolved", phase="done")
    source = layout.bundle_dir / "sources/2026-11-x.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "---\ntype: Source\ntitle: X\ndescription: d\nsource_kind: work-item\nsource_path: /work/x.md\n"
        "---\n\n## Key claims\n- One, from [X](/work/x.md).\n",
        encoding="utf-8",
        newline="",
    )
    (layout.bundle_dir / "sources/2026-11-other.md").write_text(
        "---\ntype: Source\ntitle: O\ndescription: d\nsource_path: /elsewhere.md\n---\n\nbody\n",
        encoding="utf-8",
        newline="",
    )

    preview = archive.run_archive(layout, ["work/x"], today=TODAY)
    assert [write.member for write in preview.plan.writes].count("sources/2026-11-x.md") == 1
    assert all(write.member != "sources/2026-11-other.md" for write in preview.plan.writes)

    run = archive.run_archive(layout, ["work/x"], today=TODAY, dry_run=False)

    assert run.result is not None and run.result.ok, run.result.failures if run.result is not None else None
    text = source.read_text(encoding="utf-8")
    assert "source_path: /work/_archive/x.md" in text
    assert "[X](/work/_archive/x.md)" in text


def _drained_work_item_source(layout, source_path: str) -> Path:
    """A `work-item` Source the wiki sweep would archive: every key claim
    landed in a cited ADR."""
    root = layout.bundle_dir
    (root / "adrs").mkdir(parents=True, exist_ok=True)
    (root / "adrs/a.md").write_text(
        "---\ntype: Adr\ntitle: A\ndescription: d\nstatus: accepted\ndecisions:\n  - id: D1\n    claim: One.\n"
        "sources:\n  - id: s\n    resource: /sources/2026-11-x.md\n---\n\n## Decision\nd\n",
        encoding="utf-8",
    )
    source = root / "sources/2026-11-x.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "---\ntype: Source\ntitle: X\ndescription: d\nsource_kind: work-item\n"
        f"source_path: {source_path}\norigin: work/x\n"
        "drain:\n  - claim: 1\n    landed: [/adrs/a.md#D1]\n---\n\n## Key claims\n- One.\n\n"
        "## Where it's cited in this wiki\n- [A](/adrs/a.md)\n",
        encoding="utf-8",
        newline="",
    )
    return source


def test_a_combined_sweep_defers_a_drained_source_whose_item_archives(tmp_path: Path) -> None:
    """Both lanes sweep (`paths=None`, `wiki_slugs=None`): the item archives
    and its drained Source would too. Moving the Source in the wiki half while
    the work half rewrites its `source_path` would overlap and refuse every
    run, so the sweep rebases it now and leaves its own archive to the next
    sweep -- which then succeeds with a `source_path` that still resolves."""
    layout = _layout(tmp_path)
    _write(layout, "work/x", work_status="resolved", phase="done")
    source = _drained_work_item_source(layout, "work/x.md")

    preview = archive.run_archive(layout, None, None, today=TODAY)
    assert preview.ok and not preview.conflict
    assert "sources/2026-11-x" not in preview.wiki_plan.tokens
    assert preview.deferred == ("sources/2026-11-x",)

    run = archive.run_archive(layout, None, None, today=TODAY, dry_run=False)

    assert run.ok and run.result is not None and run.result.ok
    assert (layout.bundle_dir / "work/_archive/x.md").is_file()
    assert load(source).fm_data()["source_path"] == "work/_archive/x.md"

    again = archive.run_archive(layout, None, None, today=TODAY, dry_run=False)

    assert again.ok and again.wiki is not None and again.wiki.ok
    archived = layout.bundle_dir / "sources/_archive/2026-11-x.md"
    assert archived.is_file() and not source.exists()
    assert load(archived).fm_data()["source_path"] == "work/_archive/x.md"


def test_an_explicitly_archived_source_with_its_item_is_a_visible_conflict(tmp_path: Path) -> None:
    """Naming the Source explicitly alongside its item is never resolved by
    silently skipping the rebase: the overlap stays a `conflict` refusal and
    nothing is applied."""
    layout = _layout(tmp_path)
    _write(layout, "work/x", work_status="resolved", phase="done")
    source = _drained_work_item_source(layout, "work/x.md")
    before = _snapshot(layout.bundle_dir)

    run = archive.run_archive(layout, ["work/x"], ["sources/2026-11-x"], today=TODAY, dry_run=False)

    assert not run.ok and run.conflict == ("sources/2026-11-x.md",)
    assert run.result is None and run.deferred == ()
    assert _snapshot(layout.bundle_dir) == before
    assert source.is_file()


def test_a_combined_sweep_defers_a_wiki_page_whose_move_edits_a_rebased_source(tmp_path: Path) -> None:
    """A link-only overlap: the work-item Source links a rejected proposal
    the wiki sweep archives, so that proposal's move would rewrite a link
    inside the Source. The sweep holds the proposal back (with a warning)
    rather than dropping the rebase, so the Source never keeps a dangling
    `source_path`; the next sweep archives the proposal."""
    layout = _layout(tmp_path)
    _write(layout, "work/x", work_status="resolved", phase="done")
    proposal = layout.bundle_dir / "proposals/one.md"
    proposal.parent.mkdir(parents=True, exist_ok=True)
    proposal.write_text(
        "---\ntype: Proposal\ntitle: One\ndescription: d\ntarget: adrs/one.md\npage_status: rejected\n---\n\nbody\n",
        encoding="utf-8",
        newline="",
    )
    source = layout.bundle_dir / "sources/2026-11-x.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "---\ntype: Source\ntitle: X\ndescription: d\nsource_kind: work-item\nsource_path: work/x.md\n"
        "---\n\n## Key claims\n- Filed [one](/proposals/one.md).\n",
        encoding="utf-8",
        newline="",
    )

    run = archive.run_archive(layout, None, None, today=TODAY, dry_run=False)

    assert run.ok and run.result is not None and run.result.ok
    assert run.deferred == ("proposals/one",)
    assert any("proposals/one" in warning and "next sweep" in warning for warning in archive.stranded_warnings(run))
    assert load(source).fm_data()["source_path"] == "work/_archive/x.md"
    assert proposal.is_file()

    again = archive.run_archive(layout, None, None, today=TODAY, dry_run=False)

    assert again.ok and again.deferred == () and again.wiki is not None and again.wiki.ok
    assert (layout.bundle_dir / "proposals/_archive/one.md").is_file()
    assert "[one](/proposals/_archive/one.md)" in source.read_text(encoding="utf-8")
    assert load(source).fm_data()["source_path"] == "work/_archive/x.md"


def test_a_source_path_under_the_items_directory_rebases(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _write(layout, "work/x", work_status="resolved", phase="done")
    design = layout.bundle_dir / "work/x/references/01-design.md"
    design.parent.mkdir(parents=True, exist_ok=True)
    design.write_text("# Design\n", encoding="utf-8")
    source = _drained_work_item_source(layout, "work/x/references/01-design.md")

    run = archive.run_archive(layout, ["work/x"], today=TODAY, dry_run=False)

    assert run.result is not None and run.result.ok, run.result.failures if run.result is not None else None
    assert load(source).fm_data()["source_path"] == "work/_archive/x/references/01-design.md"
    assert (layout.bundle_dir / "work/_archive/x/references/01-design.md").is_file()


def test_planning_a_rebase_leaves_the_shared_bundle_untouched(tmp_path: Path) -> None:
    """The rebase edits a fresh parse: the same bundle snapshot goes on to
    plan and apply the wiki half, so its documents must stay pristine."""
    layout = _layout(tmp_path)
    _write(layout, "work/x", work_status="resolved", phase="done")
    _drained_work_item_source(layout, "work/x.md")
    bundle = load_workspace_bundle(layout, ignore=ARCHIVE_IGNORE)
    before = bundle.concepts["sources/2026-11-x"].serialize()
    plan = plan_archive(bundle, load_items(bundle), ["work/x"])

    rebases = archive._source_rebases(plan, bundle)
    planned = archive._plan_with_source_rebase(plan, bundle, rebases)

    assert rebases == {"sources/2026-11-x.md": "work/_archive/x.md"}
    assert any(write.member == "sources/2026-11-x.md" for write in planned.writes)
    assert bundle.concepts["sources/2026-11-x"].serialize() == before
