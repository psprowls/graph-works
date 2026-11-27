"""The six acts of workspace init, and the vocabulary they report in."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import code_wiki_okf.init
import doc_wiki_okf.init
import pytest
import repositories_okf.init
import work_tracker_okf.init
from gw_kernel.workspace.context_seed import ContextValues, render_convention, shipped_conventions
from gw_kernel.workspace.errors import InitError, WorkspaceError
from gw_kernel.workspace.init import INSTALLERS, SEED_DISPATCH_TEXT, apply_init, plan_init
from ruamel.yaml import YAML

TODAY = date(2026, 8, 13)


def _init(root, **kwargs):
    return apply_init(plan_init(root, today=TODAY, **kwargs))


# --- the installer roster ---------------------------------------------------


def test_the_shipped_installers_are_the_four_packages_that_have_one():
    assert (
        code_wiki_okf.init.install_bundle,
        work_tracker_okf.init.install_bundle,
        doc_wiki_okf.init.install_bundle,
        repositories_okf.init.install_bundle,
    ) == INSTALLERS


def test_all_four_installers_land_without_a_foreign_content_refusal(tmp_path):
    from okf_ext.shape.loader import load_sections

    result = _init(tmp_path / "works")
    assert result.ok
    assert not [f for install in result.installs for f in install.install.failed]
    config = result.layout.config_dir
    assert (config / "schema" / "_base-repository.schema.json").is_file()
    assert (config / "schema" / "ReferenceRepository.schema.json").is_file()
    sections = load_sections(config / "sections")
    assert sections.fragments["see_also"]
    assert sections.fragments["plan_table"]


def _gw_files(root):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in (root / ".gw").rglob("*")
        if p.is_file() and "cache" not in p.parts
    }


def test_re_bootstrap_of_a_pre_lane_workspace_installs_only_the_lane(tmp_path):
    """The live-workspace path: an existing workspace gains the nine lane files and two tags; nothing else changes."""
    root = tmp_path / "works"
    apply_init(plan_init(root, today=TODAY, installers=INSTALLERS[:3]))
    before = _gw_files(root)
    result = _init(root)
    assert result.ok
    lane = next(install for install in result.installs if "_base-repository" in " ".join(install.install.written))
    assert set(lane.install.written) == {
        "schema/_base-repository.schema.json",
        "schema/ManagedRepository.schema.json",
        "schema/ReferenceRepository.schema.json",
        "schema/RepositorySnapshot.schema.json",
        "schema/RepositoryChangelog.schema.json",
        "sections/ManagedRepository.yaml",
        "sections/ReferenceRepository.yaml",
        "sections/RepositorySnapshot.yaml",
        "sections/RepositoryChangelog.yaml",
    }
    after = _gw_files(root)
    changed = {k for k in before if before[k] != after.get(k)}
    assert changed <= {".gw/tags.yaml"}
    assert plan_init(root, today=TODAY).is_empty


# --- planning writes nothing ------------------------------------------------


def test_planning_touches_no_disk(tmp_path):
    root = tmp_path / "works"
    plan = plan_init(root, today=TODAY)
    assert not root.exists()
    assert not plan.is_empty
    assert plan.ok


def test_a_root_that_is_a_file_is_caller_error(tmp_path):
    path = tmp_path / "works"
    path.write_text("not a directory", encoding="utf-8")
    with pytest.raises(InitError):
        plan_init(path, today=TODAY)


def test_plan_init_refuses_without_hard_link_support(tmp_path, monkeypatch):
    from gw_kernel.workspace import anchors

    monkeypatch.setattr(anchors, "hard_links_supported", lambda path: False)
    root = tmp_path / "works"
    with pytest.raises(InitError) as caught:
        plan_init(root, today=TODAY)
    assert str(caught.value) == anchors._hard_link_refusal_message(root.resolve())


def test_plan_init_creates_nothing_when_hard_links_are_unsupported(tmp_path, monkeypatch):
    from gw_kernel.workspace import anchors

    monkeypatch.setattr(anchors, "hard_links_supported", lambda path: False)
    root = tmp_path / "works"
    with pytest.raises(InitError):
        plan_init(root, today=TODAY)
    assert not root.exists()


def test_plan_init_refuses_without_long_path_support(tmp_path, monkeypatch):
    from gw_kernel.workspace import anchors

    monkeypatch.setattr(anchors, "long_paths_enabled", lambda: False)
    root = tmp_path / "works"
    with pytest.raises(InitError) as caught:
        plan_init(root, today=TODAY)
    assert str(caught.value) == anchors._long_path_refusal_message()


def test_plan_init_creates_nothing_when_long_paths_are_unsupported(tmp_path, monkeypatch):
    from gw_kernel.workspace import anchors

    monkeypatch.setattr(anchors, "long_paths_enabled", lambda: False)
    root = tmp_path / "works"
    with pytest.raises(InitError):
        plan_init(root, today=TODAY)
    assert not root.exists()


def test_plan_init_checks_long_paths_before_hard_links(tmp_path, monkeypatch):
    """`_WindowsAnchor.__init__` checks long paths before hard links
    (anchors.py:703 then :706); `plan_init` must raise the same refusal
    first when both checks would fail, so the two call sites never disagree
    about which refusal a caller sees."""
    from gw_kernel.workspace import anchors

    monkeypatch.setattr(anchors, "long_paths_enabled", lambda: False)
    monkeypatch.setattr(anchors, "hard_links_supported", lambda path: False)
    root = tmp_path / "works"
    with pytest.raises(InitError) as caught:
        plan_init(root, today=TODAY)
    assert str(caught.value) == anchors._long_path_refusal_message()


# --- act 1: directories -----------------------------------------------------


def test_apply_creates_every_layout_directory(tmp_path):
    result = _init(tmp_path / "works")
    for directory in result.layout.directories:
        assert directory.is_dir(), directory


# --- act 2: the workspace's own gitignore, nested under .gw/ ----------------


def test_the_gitignore_holds_the_two_gitignored_members(tmp_path):
    result = _init(tmp_path / "works")
    text = (result.layout.config_dir / ".gitignore").read_text(encoding="utf-8")
    assert "/cache/" in text
    assert "/worktrees/" in text


def test_the_repo_gitignore_is_never_edited(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    repo_gitignore = repo / ".gitignore"
    repo_gitignore.write_text("*.pyc\n", encoding="utf-8")
    _init(repo / ".works")
    assert repo_gitignore.read_text(encoding="utf-8") == "*.pyc\n"


def test_a_hand_written_gitignore_gains_only_the_missing_entry(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    gw = root / ".gw"
    gw.mkdir()
    (gw / ".gitignore").write_text("/cache/\n*.tmp", encoding="utf-8")
    _init(root)
    text = (gw / ".gitignore").read_text(encoding="utf-8")
    assert text.count("/cache/") == 1
    assert "*.tmp" in text
    assert "/worktrees/" in text


def test_a_workspace_with_no_gitignorable_members_writes_no_gitignore(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text(
        f'version: 1\nlayout:\n  cache_dir: "{tmp_path / "c"}"\n  worktrees_dir: "{tmp_path / "w"}"\n',
        encoding="utf-8",
    )
    apply_init(plan_init(root, today=TODAY))
    assert not (root / ".gw" / ".gitignore").exists()


# --- act 2b: the root gitignore keeps the local manifest out of git ---------


def test_a_fresh_init_writes_a_root_gitignore_holding_the_local_manifest(tmp_path):
    result = _init(tmp_path / "works")
    text = (result.layout.root / ".gitignore").read_text(encoding="utf-8")
    assert "workspace.local.yaml" in text


def test_a_hand_written_root_gitignore_gains_only_the_missing_line(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / ".gitignore").write_text("*.tmp", encoding="utf-8")
    _init(root)
    text = (root / ".gitignore").read_text(encoding="utf-8")
    # Pins the actual line set, not just substring presence: a separator-less
    # append ("*.tmpworkspace.local.yaml") would still satisfy weaker
    # `in`/`count` checks but corrupts the pre-existing line.
    assert text.splitlines() == [
        "*.tmp",
        "workspace.local.yaml",
        "/workflow.local.yaml",
        "/okf/repositories/*/references/git/",
    ]


def test_a_root_gitignore_that_already_has_the_line_is_not_rewritten(tmp_path):
    root = tmp_path / "works"
    _init(root)
    before = (root / ".gitignore").read_bytes()
    _init(root)
    assert (root / ".gitignore").read_bytes() == before
    assert (root / ".gitignore").read_text(encoding="utf-8").count("workspace.local.yaml") == 1


def test_the_repo_root_gitignore_is_still_never_edited_in_the_works_shape(tmp_path):
    # layout.root is <repo>/.works here, so the workspace's own root gitignore
    # is <repo>/.works/.gitignore and the repo's stays untouched.
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    repo_gitignore = repo / ".gitignore"
    repo_gitignore.write_text("*.pyc\n", encoding="utf-8")
    result = _init(repo / ".works")
    assert repo_gitignore.read_text(encoding="utf-8") == "*.pyc\n"
    assert "workspace.local.yaml" in (result.layout.root / ".gitignore").read_text(encoding="utf-8")


# --- the ticket's own acceptance: everything collapses into .gw/ ------------


def test_a_fresh_bootstrap_produces_exactly_the_gw_tree(tmp_path):
    """`<root>/{workspace.yaml, .gw/, okf/}`, with `.gw/` holding the config
    dir's own members -- cache, worktrees, gitignore, and the installers'
    declarations. `repositories:`/`ignore:` live inside `workspace.yaml`
    itself -- no other file carries them."""
    result = _init(tmp_path / "works")
    root = result.layout.root

    assert {path.name for path in root.iterdir()} == {
        "workspace.yaml",
        "workflow.yaml",
        ".gitignore",
        ".gw",
        "okf",
        "CLAUDE.md",
        "AGENTS.md",
    }
    gw_members = {path.name for path in (root / ".gw").iterdir()}
    assert {"cache", "worktrees", ".gitignore"} <= gw_members
    assert not (root / ".gw" / "_repositories.yaml").exists()
    assert not (root / "okf" / "_repositories.yaml").exists()
    assert "repositories:" in (root / "workspace.yaml").read_text(encoding="utf-8")


# --- act 3: the manifest ----------------------------------------------------


def test_the_manifest_is_written_once_and_never_overwritten(tmp_path):
    root = tmp_path / "works"
    _init(root, topic="My Works")
    before = (root / "workspace.yaml").read_text(encoding="utf-8")
    assert "My Works" in before
    _init(root, topic="A Different Topic")
    assert (root / "workspace.yaml").read_text(encoding="utf-8") == before


# --- act 7: the config catalog's projection ---------------------------------


def test_gw_init_writes_the_config_projection(tmp_path):
    plan = plan_init(tmp_path / "works", today=TODAY)
    result = apply_init(plan)
    projection = plan.layout.cache_dir / "config.json"
    assert projection.is_file()
    assert result.changed


def test_a_second_init_does_not_report_changed_for_an_unchanged_projection(tmp_path):
    root = tmp_path / "works"
    apply_init(plan_init(root, today=TODAY))
    second_result = apply_init(plan_init(root, today=TODAY))
    assert not second_result.changed


# --- act 4: the bundle scaffold, and its declaration routing ----------------


def test_the_scaffold_routes_declarations_and_leaves_the_rest_in_the_bundle(tmp_path):
    result = _init(tmp_path / "works")
    layout = result.layout
    assert (layout.bundle_dir / "index.md").is_file()
    assert (layout.bundle_dir / "log.md").is_file()
    assert (layout.config_dir / "tags.yaml").is_file()
    assert not (layout.bundle_dir / "tags.yaml").exists()


# --- act 5: the installers --------------------------------------------------


def test_both_installers_land_their_declarations_under_the_config_dir(tmp_path):
    result = _init(tmp_path / "works")
    layout = result.layout
    assert (layout.config_dir / "schema" / "Package.schema.json").is_file()
    assert (layout.config_dir / "sections" / "Package.yaml").is_file()
    assert (layout.config_dir / "schema" / "Feature.schema.json").is_file()
    assert (layout.config_dir / "sections" / "Feature.yaml").is_file()
    assert result.ok


def test_the_installer_roster_is_injectable(tmp_path):
    result = _init(tmp_path / "works", installers=())
    assert result.installs == ()
    assert (result.layout.bundle_dir / "index.md").is_file()
    assert not (result.layout.config_dir / "schema").exists()


# --- act 3: repositories/ignore, seeded from the layout into workspace.yaml -


def test_a_declared_repository_round_trips_through_load_config(tmp_path):
    from code_wiki_okf.config import load_config

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    result = _init(repo / ".works")
    config = load_config(
        result.layout.bundle_dir,
        config_path=result.layout.manifest_path,
        graph_dir=result.layout.cache_dir,
        declarations_dir=result.layout.config_dir,
    )
    assert config.graph_dir == result.layout.cache_dir
    assert config.declarations_dir == result.layout.config_dir
    assert [entry.name for entry in config.repos] == [repo.name]
    assert config.repos[0].path == repo.resolve()
    assert config.repos[0].ignore == (".works/**",)


def test_declared_repository_path_climbs_from_workspace_root_not_bundle_dir(tmp_path):
    """The written `repositories.<name>.path` is relative to `layout.root`
    (where `workspace.yaml` lives) -- one `..` segment here, not two, since
    `layout.bundle_dir` sits one level inside `layout.root`."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    result = _init(repo / ".works")

    raw = result.layout.manifest_path.read_text(encoding="utf-8")
    match = re.search(r'path:\s*"?([^"\n]+)"?', raw)
    assert match is not None
    assert match.group(1) == ".."


def test_a_workspace_outside_a_repo_declares_no_repository(tmp_path):
    from code_wiki_okf.config import load_config

    result = _init(tmp_path / "works")
    config = load_config(
        result.layout.bundle_dir,
        config_path=result.layout.manifest_path,
        graph_dir=result.layout.cache_dir,
        declarations_dir=result.layout.config_dir,
    )
    assert config.repos == ()
    assert config.graph_dir == result.layout.cache_dir


def test_an_explicit_repo_root_overrides_detection(tmp_path):
    from code_wiki_okf.config import load_config

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    result = _init(tmp_path / "works", repo_root=elsewhere)
    assert result.layout.repo_root == elsewhere.resolve()
    config = load_config(
        result.layout.bundle_dir,
        config_path=result.layout.manifest_path,
        graph_dir=result.layout.cache_dir,
        declarations_dir=result.layout.config_dir,
    )
    assert [entry.name for entry in config.repos] == ["elsewhere"]


def test_a_stray_repositories_yaml_is_inert_dead_weight(tmp_path):
    """A `.gw/_repositories.yaml` file is not read or written by init. If one
    exists on disk, init leaves it untouched and does not let its content
    influence `workspace.yaml`."""
    root = tmp_path / "works"
    root.mkdir()
    gw = root / ".gw"
    gw.mkdir()
    stray = gw / "_repositories.yaml"
    edited = "repositories:\n  hand-edited:\n    path: /nowhere\n"
    stray.write_text(edited, encoding="utf-8")
    _init(root)
    assert stray.read_text(encoding="utf-8") == edited
    assert "hand-edited" not in (root / "workspace.yaml").read_text(encoding="utf-8")


# --- act 4: AGENTS.md at the workspace root, and the CLAUDE.md pointer -------


def test_a_fresh_init_writes_agents_md_and_the_claude_pointer(tmp_path):
    result = _init(tmp_path / "works", topic="Demo")
    agents = (result.layout.root / "AGENTS.md").read_text(encoding="utf-8")
    claude = (result.layout.root / "CLAUDE.md").read_text(encoding="utf-8")
    style_and_log = (result.layout.root / ".gw" / "conventions" / "style-and-log.md").read_text(encoding="utf-8")
    assert claude == "@AGENTS.md\n"
    assert "## Style" in style_and_log
    assert "## Log format" in style_and_log
    assert "`Demo`" in agents
    assert "## Local Conventions" not in agents
    assert agents.startswith("# Demo workspace\n")


def test_the_rendered_archive_row_names_drained_sources(tmp_path):
    """`gw archive`'s no-target wiki sweep also takes drained Sources."""
    result = _init(tmp_path / "works", topic="Demo")
    cli = (result.layout.root / ".gw" / "conventions" / "cli.md").read_text(encoding="utf-8")
    row = next(line for line in cli.splitlines() if line.startswith("| `gw archive` |"))
    assert "drained Sources" in row


def test_the_header_is_stable_across_reinits_on_different_days(tmp_path):
    # The rendered body must not vary run to run: `initialized_at` is read
    # back from the manifest, never from `today`.
    root = tmp_path / "works"
    _init(root)
    assert "2026-08-13" in (root / "AGENTS.md").read_text(encoding="utf-8")
    assert plan_init(root, today=date(2030, 1, 1)).is_empty


def test_a_manifest_missing_initialized_at_does_not_reread_the_clock_on_reinit(tmp_path):
    # A real, reachable case: an existing `workspace.yaml` that happens to
    # lack `initialized_at` (e.g. hand-written, or from before this key
    # existed). `manifest.initialized_at` then defaults to "" on every read,
    # so `manifest.initialized_at or today.isoformat()` used to fall through
    # to the clock every single re-plan -- contradicting "gw never reads the
    # clock" and making the header (and `plan_init(...).is_empty`) vary run
    # to run.
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text("version: 1\n", encoding="utf-8")

    apply_init(plan_init(root, today=date(2026, 1, 1)))
    agents_after_first_apply = (root / "AGENTS.md").read_text(encoding="utf-8")

    second_plan = plan_init(root, today=date(2030, 1, 1))
    assert second_plan.is_empty
    apply_init(second_plan)
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == agents_after_first_apply


def test_the_rendered_header_names_the_layout_not_a_machine_path(tmp_path):
    result = _init(tmp_path / "works")
    agents = (result.layout.root / "AGENTS.md").read_text(encoding="utf-8")
    assert str(result.layout.root) not in agents
    assert "/Users/" not in agents
    assert "`okf/`" in agents
    assert "`.gw/`" in agents


def test_agents_template_names_reconciliation_points(tmp_path):
    result = _init(tmp_path / "works")
    bundle = (result.layout.root / ".gw" / "conventions" / "bundle.md").read_text(encoding="utf-8")
    assert (
        "Work-lane indexes are reconciled by `gw scan`, `gw work regen-index` and auto-drive wrap-up; "
        "lint reports drift in between."
    ) in bundle


def test_context_files_land_at_the_workspace_root_never_the_repo_root(tmp_path):
    # D-001: in the in-repo `.works` shape the repo's own AGENTS.md is foreign
    # content that whole-body regeneration must never touch.
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "AGENTS.md").write_text("# The repo's own file\n", encoding="utf-8")
    result = _init(repo / ".works")
    assert (result.layout.root / "AGENTS.md").is_file()
    assert (result.layout.root / "CLAUDE.md").is_file()
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == "# The repo's own file\n"
    assert not (repo / "CLAUDE.md").exists()


def test_prose_appended_below_the_section_is_regenerated_away(tmp_path):
    # Everything from `## Workspace Conventions` down is gw's: text appended
    # there is lost on the next bootstrap, by design (D-003).
    root = tmp_path / "works"
    _init(root)
    path = root / "AGENTS.md"
    original = path.read_text(encoding="utf-8")
    path.write_text(original + "\nTeam-specific note.\n", encoding="utf-8", newline="")
    _init(root)
    assert path.read_text(encoding="utf-8") == original


def test_owner_prose_above_the_section_survives_reinit(tmp_path):
    """The owner's head is carried byte for byte, CRLF included, even when
    the gw section beneath it actually changes and the write executes --
    which is why `_context_writes` reads with `read_bytes().decode(...)`."""
    root = tmp_path / "works"
    _init(root)
    path = root / "AGENTS.md"
    _, sep, section = path.read_bytes().decode("utf-8").rpartition("## Workspace Conventions\n")
    path.write_text("# Ours\r\n\r\nWhat this is.\r\n\r\n" + sep + section, encoding="utf-8", newline="")
    assert plan_init(root, today=TODAY).is_empty
    ownership = section.splitlines(keepends=True)[:2]  # blank line, then the ownership sentence
    path.write_text(
        "# Ours\r\n\r\nWhat this is.\r\n\r\n" + sep + "".join(ownership) + "stale\n", encoding="utf-8", newline=""
    )
    plan = plan_init(root, today=TODAY)
    assert "+ AGENTS.md" in plan.diff().splitlines()
    apply_init(plan)
    assert path.read_bytes().startswith(b"# Ours\r\n\r\nWhat this is.\r\n\r\n## Workspace Conventions")
    assert path.read_bytes().decode("utf-8").endswith(section)


def _values(root, **overrides):
    fields = {
        "topic": None,
        "initialized_at": "2026-08-13",
        "bundle_dir": "okf",
        "config_dir": ".gw",
        "workflow_file": "workflow.yaml",
        "workflow_local_file": "workflow.local.yaml",
    }
    fields.update(overrides)
    return ContextValues(**fields)


def test_a_first_init_writes_the_root_and_every_convention(tmp_path):
    root = tmp_path / "works"
    _init(root)
    assert sorted(p.name for p in (root / ".gw" / "conventions").iterdir()) == sorted(shipped_conventions())
    assert "## Workspace Conventions" in (root / "AGENTS.md").read_text(encoding="utf-8")
    for name in shipped_conventions():
        on_disk = (root / ".gw" / "conventions" / name).read_bytes().decode("utf-8")
        assert on_disk == render_convention(name, _values(root))
    assert plan_init(root, today=TODAY).is_empty


def test_the_conventions_are_not_gitignored(tmp_path):
    root = tmp_path / "works"
    _init(root)
    for gitignore in (root / ".gitignore", root / ".gw" / ".gitignore"):
        assert "conventions" not in gitignore.read_text(encoding="utf-8")


def test_every_link_in_the_root_resolves(tmp_path):
    root = tmp_path / "works"
    _init(root)
    targets = re.findall(r"\]\(([^)/][^)]*\.md)\)", (root / "AGENTS.md").read_text(encoding="utf-8"))
    assert targets
    for target in targets:
        assert (root / target).is_file(), target


def test_conventions_follow_a_relocated_config_dir(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text(
        "version: 1\ninitialized_at: '2026-08-13'\nlayout:\n  config_dir: control\n", encoding="utf-8", newline=""
    )
    apply_init(plan_init(root, today=TODAY))
    assert (root / "control" / "conventions" / "layout.md").is_file()
    assert not (root / ".gw" / "conventions").exists()
    targets = re.findall(r"\]\(([^)/][^)]*\.md)\)", (root / "AGENTS.md").read_text(encoding="utf-8"))
    assert targets
    for target in targets:
        assert target.startswith("control/conventions/") and (root / target).is_file()
    assert plan_init(root, today=TODAY).is_empty


def test_a_legacy_file_keeps_its_local_conventions_content(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    path = root / "AGENTS.md"
    legacy = "# Graph-Works Workspace\n\nold\n\n## Local Conventions\n\nTeam note.\n"
    path.write_text(legacy, encoding="utf-8", newline="")
    apply_init(plan_init(root, today=TODAY))
    text = path.read_text(encoding="utf-8")
    assert text.index("Team note.") < text.index("## Workspace Conventions")
    assert "old\n" not in text
    assert plan_init(root, today=TODAY).is_empty


def _foreign_notices(diff):
    return [line for line in diff.splitlines() if line.startswith("! AGENTS.md:")]


def test_a_file_with_neither_heading_is_kept_and_noticed_once(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    path = root / "AGENTS.md"
    path.write_text("# Hand written\n", encoding="utf-8", newline="")
    plan = plan_init(root, today=TODAY)
    assert _foreign_notices(plan.diff()) == [
        "! AGENTS.md: existing text kept above `## Workspace Conventions`; review it and remove anything stale."
    ]
    apply_init(plan)
    assert path.read_text(encoding="utf-8").startswith("# Hand written\n\n## Workspace Conventions\n")
    second = plan_init(root, today=TODAY)
    assert second.is_empty
    assert not _foreign_notices(second.diff())


def test_a_stray_generated_convention_is_deleted(tmp_path):
    root = tmp_path / "works"
    _init(root)
    stray = root / ".gw" / "conventions" / "old-name.md"
    stray.write_text(render_convention("cli.md", _values(root)), encoding="utf-8", newline="")
    plan = plan_init(root, today=TODAY)
    assert "- .gw/conventions/old-name.md" in plan.diff().splitlines()
    assert not plan.is_empty
    result = apply_init(plan)
    assert not stray.exists()
    assert ".gw/conventions/old-name.md" in result.deleted
    assert plan_init(root, today=TODAY).is_empty


def test_a_foreign_file_in_conventions_is_left_and_reported(tmp_path):
    root = tmp_path / "works"
    _init(root)
    mine = root / ".gw" / "conventions" / "mine.md"
    mine.write_text("# Mine\n", encoding="utf-8", newline="")
    plan = plan_init(root, today=TODAY)
    assert "! .gw/conventions/mine.md: not written by gw bootstrap; left in place." in plan.diff().splitlines()
    assert plan.is_empty
    apply_init(plan)
    assert mine.read_text(encoding="utf-8") == "# Mine\n"


def test_a_non_markdown_file_in_conventions_is_ignored(tmp_path):
    root = tmp_path / "works"
    _init(root)
    (root / ".gw" / "conventions" / "notes.txt").write_text("hi\n", encoding="utf-8", newline="")
    (root / ".gw" / "conventions" / "sub.md").mkdir()
    plan = plan_init(root, today=TODAY)
    assert plan.is_empty
    assert "conventions" not in plan.diff()


def test_a_non_utf8_stray_in_conventions_is_left_and_reported(tmp_path):
    root = tmp_path / "works"
    _init(root)
    stray = root / ".gw" / "conventions" / "latin.md"
    stray.write_bytes(b"caf\xe9\n")
    plan = plan_init(root, today=TODAY)
    assert "! .gw/conventions/latin.md: not written by gw bootstrap; left in place." in plan.diff().splitlines()
    assert plan.is_empty
    apply_init(plan)
    assert stray.read_bytes() == b"caf\xe9\n"


def test_a_non_utf8_shipped_convention_is_regenerated(tmp_path):
    root = tmp_path / "works"
    _init(root)
    path = root / ".gw" / "conventions" / "cli.md"
    path.write_bytes(b"caf\xe9\n")
    plan = plan_init(root, today=TODAY)
    assert "+ .gw/conventions/cli.md" in plan.diff().splitlines()
    apply_init(plan)
    assert path.read_bytes().decode("utf-8") == render_convention("cli.md", _values(root))
    assert plan_init(root, today=TODAY).is_empty


def test_a_directory_at_a_shipped_convention_name_is_refused_at_plan_time(tmp_path):
    root = tmp_path / "works"
    _init(root)
    path = root / ".gw" / "conventions" / "cli.md"
    path.unlink()
    path.mkdir()
    with pytest.raises(InitError, match=r"cli\.md"):
        plan_init(root, today=TODAY)


def test_a_hand_edited_convention_is_regenerated(tmp_path):
    root = tmp_path / "works"
    _init(root)
    path = root / ".gw" / "conventions" / "pipeline.md"
    path.write_text("# Mine now\n", encoding="utf-8", newline="")
    plan = plan_init(root, today=TODAY)
    assert "+ .gw/conventions/pipeline.md" in plan.diff().splitlines()
    apply_init(plan)
    assert path.read_bytes().decode("utf-8") == render_convention("pipeline.md", _values(root))


def test_a_hand_edited_claude_md_is_replaced_by_the_pointer(tmp_path):
    root = tmp_path / "works"
    _init(root)
    path = root / "CLAUDE.md"
    path.write_text("# Custom\n\n## Style\n\nMine.\n", encoding="utf-8", newline="")
    plan = plan_init(root, today=TODAY)
    assert "+ CLAUDE.md" in plan.diff().splitlines()
    apply_init(plan)
    assert path.read_text(encoding="utf-8") == "@AGENTS.md\n"


def test_a_stale_bundle_context_pair_is_previewed_deleted_and_reported(tmp_path):
    # The pre-merge layout hand-carried okf/AGENTS.md + okf/CLAUDE.md; the
    # merged root file absorbs them, so bootstrap removes them -- as a
    # planned act the caller sees before apply (ADR-0022), then a second
    # plan is empty.
    root = tmp_path / "works"
    _init(root)
    stale_agents = root / "okf" / "AGENTS.md"
    stale_claude = root / "okf" / "CLAUDE.md"
    stale_agents.write_text("# old bundle file\n", encoding="utf-8", newline="")
    stale_claude.write_text("@AGENTS.md", encoding="utf-8", newline="")

    plan = plan_init(root, today=TODAY)
    lines = plan.diff().splitlines()
    assert "- okf/AGENTS.md" in lines
    assert "- okf/CLAUDE.md" in lines
    assert stale_agents.is_file()  # planning touches no disk

    result = apply_init(plan)
    assert not stale_agents.exists()
    assert not stale_claude.exists()
    assert result.deleted == ("okf/AGENTS.md", "okf/CLAUDE.md")
    assert result.changed
    assert "- okf/AGENTS.md" in result.diff().splitlines()
    assert "okf/AGENTS.md" not in result.written
    assert plan_init(root, today=TODAY).is_empty


def test_a_delete_label_follows_a_customized_bundle_dir(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text(
        "version: 1\ninitialized_at: '2026-08-13'\nlayout:\n  bundle_dir: content\n",
        encoding="utf-8",
        newline="",
    )
    _init(root)
    (root / "content" / "AGENTS.md").write_text("stale\n", encoding="utf-8", newline="")
    assert "- content/AGENTS.md" in plan_init(root, today=TODAY).diff().splitlines()


def test_no_stale_delete_is_planned_when_bundle_dir_resolves_to_root(tmp_path):
    # Pathological but not rejected anywhere: `layout.bundle_dir: .` makes
    # `layout.bundle_dir` equal `layout.root`, so a naive `_stale_bundle_
    # context_deletes` would target the exact `<root>/AGENTS.md` and
    # `<root>/CLAUDE.md` act 4 just wrote in the same plan -- and
    # `apply_init` would write, then immediately unlink, both files on every
    # run.
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text(
        "version: 1\ninitialized_at: '2026-08-13'\nlayout:\n  bundle_dir: .\n",
        encoding="utf-8",
        newline="",
    )
    result = _init(root)
    assert result.layout.bundle_dir == result.layout.root
    assert (root / "AGENTS.md").is_file()
    assert (root / "CLAUDE.md").is_file()

    lines = plan_init(root, today=TODAY).diff().splitlines()
    assert not any(line.startswith("- ") for line in lines)

    second = apply_init(plan_init(root, today=TODAY))
    assert second.deleted == ()


def test_a_directory_at_the_stale_path_is_left_alone(tmp_path):
    root = tmp_path / "works"
    _init(root)
    (root / "okf" / "AGENTS.md").mkdir()
    plan = plan_init(root, today=TODAY)
    assert not any(line.startswith("- ") for line in plan.diff().splitlines())
    assert (root / "okf" / "AGENTS.md").is_dir()


def test_a_planned_delete_whose_file_vanished_before_apply_is_not_an_error(tmp_path):
    root = tmp_path / "works"
    _init(root)
    stale = root / "okf" / "AGENTS.md"
    stale.write_text("stale\n", encoding="utf-8", newline="")
    plan = plan_init(root, today=TODAY)
    stale.unlink()
    result = apply_init(plan)
    assert result.ok
    assert result.deleted == ("okf/AGENTS.md",)


# --- idempotence ------------------------------------------------------------


def test_a_second_plan_over_an_initialized_workspace_is_empty(tmp_path):
    root = tmp_path / "works"
    _init(root)
    assert plan_init(root, today=TODAY).is_empty


def test_a_second_apply_reports_no_change(tmp_path):
    root = tmp_path / "works"
    _init(root)
    assert not _init(root).changed


def test_a_first_apply_reports_change_and_renders_a_diff(tmp_path):
    result = _init(tmp_path / "works")
    assert result.changed
    rendered = result.diff()
    assert "workspace.yaml" in rendered
    assert ".gitignore" in rendered
    assert not any(line.startswith("- ") for line in rendered.splitlines())


def test_a_plan_over_a_customized_workspace_previews_that_workspace(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text("version: 1\nlayout:\n  bundle_dir: wiki\n", encoding="utf-8")
    apply_init(plan_init(root, today=TODAY))
    assert (root / "wiki" / "index.md").is_file()
    assert not (root / "okf").exists()


# --- the seeded relay tail --------------------------------------------------


def test_seed_text_loads_to_the_seed_data():
    from gw_kernel.workspace.init import SEED_DISPATCH, SEED_DISPATCH_TEXT
    from gw_kernel.workspace.pipeline import RELAY_TAIL_SEED
    from ruamel.yaml import YAML

    loaded = YAML(typ="safe").load(SEED_DISPATCH_TEXT)
    assert loaded == SEED_DISPATCH
    assert loaded["pipeline"]["rules"][0]["prompt_tail"] == RELAY_TAIL_SEED
    assert loaded["pipeline"]["rules"][0]["match"] == {"stage": "finish"}
    assert "packages/gw-kernel/docs/dispatch-rules.md" in SEED_DISPATCH_TEXT


def test_bootstrap_writes_the_seed_text_verbatim(tmp_path):
    from gw_kernel.workspace.init import SEED_DISPATCH_TEXT

    result = _init(tmp_path / "works")
    written = (result.layout.root / "workflow.yaml").read_text(encoding="utf-8")
    assert written == SEED_DISPATCH_TEXT


def _uncomment_example(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    out = [("  " + line[4:]) if line.startswith("  # ") else line for line in lines]
    return "\n".join(out), sum(a != b for a, b in zip(lines, out, strict=True))


def test_seed_example_uncomments_to_a_valid_config(tmp_path):
    from gw_kernel.workspace.dispatch_config import load_dispatch_config
    from gw_kernel.workspace.init import SEED_DISPATCH_TEXT

    uncommented, changed = _uncomment_example(SEED_DISPATCH_TEXT)
    assert changed == 6
    result = _init(tmp_path / "works")
    shared = result.layout.root / "workflow.yaml"
    shared.write_text(uncommented, encoding="utf-8", newline="")
    config = load_dispatch_config(result.layout)
    assert config.path_rules[-1].rule.name == "features-skip-plan"
    assert config.path_rules[-1].rule.stages == ("design", "execute", "finish")
    assert config.artifacts["design"].file == "01-design.md"
    assert config.artifacts["design"].origin == str(shared)
    assert len(config.rules) == 1


def test_a_fresh_workspace_is_born_with_a_relay_tail(tmp_path):
    from gw_kernel.workspace.dispatch import resolve_dispatch
    from gw_kernel.workspace.dispatch_config import load_dispatch_config
    from gw_kernel.workspace.pipeline import RELAY_TAIL_SEED

    result = _init(tmp_path / "works")
    config = load_dispatch_config(result.layout)
    assert len(config.rules) == 1
    assert config.rules[0].fields["prompt_tail"] == RELAY_TAIL_SEED
    assert resolve_dispatch({"stage": "finish"}, rules=config.rules).profile.prompt_tail == RELAY_TAIL_SEED
    assert RELAY_TAIL_SEED.startswith("Auto-drive context:")
    assert "{merge_target}" in RELAY_TAIL_SEED


# --- the plan's own renderer -------------------------------------------------


def test_a_fresh_plan_renders_every_act_it_will_perform(tmp_path):
    root = tmp_path / "works"

    lines = plan_init(root, today=TODAY, topic="Demo").diff().splitlines()

    assert f"+ {root.resolve()}/" in lines
    assert "+ .gitignore" in lines
    assert "+ .gw/.gitignore" in lines
    assert "+ workspace.yaml" in lines
    assert "+ index.md" in lines
    assert "+ schema/Package.schema.json" in lines


def test_a_fresh_plan_never_mentions_repositories_yaml(tmp_path):
    """`repositories:`/`ignore:` are rendered straight into act 3's own
    `workspace.yaml` write, so no line in the plan -- not act 3's, not any
    installer's -- names `_repositories.yaml`."""
    lines = plan_init(tmp_path / "works", today=TODAY).diff().splitlines()

    assert not any("_repositories.yaml" in line for line in lines)


def test_a_second_plan_renders_no_additions(tmp_path):
    """Idempotence, in the renderer's vocabulary.

    Not "empty": the three scaffold members come back as `already-present` skips,
    exactly as they do from `WorkspaceInit.diff()` on a second apply. The property
    that matters is that nothing is *added*.
    """
    root = tmp_path / "works"
    _init(root)

    plan = plan_init(root, today=TODAY)

    assert plan.is_empty
    assert [line for line in plan.diff().splitlines() if line.startswith("+ ")] == []
    assert plan.diff() == apply_init(plan_init(root, today=TODAY)).diff()


def test_a_refused_plan_renders_the_refusal(tmp_path):
    root = tmp_path / "works"
    (root / "okf").mkdir(parents=True)
    (root / "okf" / "index.md").write_text("# My authored index\n", encoding="utf-8")

    plan = plan_init(root, today=TODAY, topic="Demo")

    assert not plan.ok
    assert [line for line in plan.diff().splitlines() if line.startswith("! index.md: ")]


def test_init_adds_only_missing_reference_preserving_authored_bytes(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    authored = "# heading\r\nversion: 1\r\ntopic: t # keep\r\n# end\r\n"
    (root / "workspace.yaml").write_bytes(authored.encode())
    shared = root / "workflow.yaml"
    shared.write_bytes(b"# custom\npipeline: {rules: []}\n")
    before = shared.read_bytes()
    plan = plan_init(root, today=TODAY)
    apply_init(plan)
    updated = (root / "workspace.yaml").read_bytes().decode()
    assert updated.replace("workflow_config: workflow.yaml\r\n", "") == authored
    assert shared.read_bytes() == before
    assert "/workflow.local.yaml" in (root / ".gitignore").read_text()
    assert not (root / "workflow.local.yaml").exists()
    assert plan_init(root, today=TODAY).is_empty


def test_init_refuses_retired_settings_without_mutation(tmp_path):
    from gw_kernel.workspace.errors import WorkspaceError

    root = tmp_path / "works"
    root.mkdir()
    manifest = root / "workspace.yaml"
    manifest.write_text("version: 1\nworkflow: {pipeline: {}}\n", encoding="utf-8")
    before = manifest.read_bytes()
    with pytest.raises(WorkspaceError, match="retired key"):
        plan_init(root, today=TODAY)
    assert manifest.read_bytes() == before
    assert list(root.iterdir()) == [manifest]


def test_init_refuses_stale_plan_before_any_write(tmp_path):
    from gw_kernel.workspace.errors import WorkspaceError

    root = tmp_path / "works"
    plan = plan_init(root, today=TODAY)
    root.mkdir()
    (root / "workflow.local.yaml").write_text("pipeline: {rules: []}\n", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="changed"):
        apply_init(plan)
    assert not (root / "workspace.yaml").exists()


@pytest.mark.parametrize(
    "authored,inserted",
    [
        ("{version: 1, topic: t}\n", ", workflow_config: workflow.yaml"),
        ("version: 1\n...\n", "workflow_config: workflow.yaml\n"),
        ("version: 1", "\nworkflow_config: workflow.yaml\n"),
    ],
)
def test_init_narrow_pointer_insert_handles_authored_yaml_styles(tmp_path, authored, inserted):
    root = tmp_path / "works"
    root.mkdir()
    manifest = root / "workspace.yaml"
    manifest.write_bytes(authored.encode())
    apply_init(plan_init(root, today=TODAY))
    assert manifest.read_bytes().decode().replace(inserted, "") == authored


def test_init_reports_alternate_local_ignore_without_editing_external_repo(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    alternate = tmp_path / "other-repo"
    alternate.mkdir()
    ignore = alternate / ".gitignore"
    ignore.write_text("# user\n", encoding="utf-8")
    shared = alternate / "rules.yml"
    shared.write_text("pipeline: {rules: []}\n", encoding="utf-8")
    (root / "workspace.yaml").write_text(f"version: 1\nworkflow_config: {shared}\n", encoding="utf-8")
    plan = plan_init(root, today=TODAY)
    assert str(alternate / "rules.local.yml") in plan.diff()
    assert "/rules.local.yml" in plan.diff()
    apply_init(plan)
    assert ignore.read_bytes() == b"# user\n"
    assert not (alternate / "rules.local.yml").exists()


def test_init_refuses_manifest_changed_while_planning(tmp_path, monkeypatch):
    import importlib

    module = importlib.import_module("gw_kernel.workspace.init")
    from gw_kernel.workspace.errors import WorkspaceError

    root = tmp_path / "works"
    root.mkdir()
    manifest = root / "workspace.yaml"
    manifest.write_text("version: 1\n# original\n", encoding="utf-8")
    real = module.load_prospective_dispatch_config

    def changing(layout, **kwargs):
        manifest.write_text("version: 1\n# concurrent author\n", encoding="utf-8")
        return real(layout, **kwargs)

    monkeypatch.setattr(module, "load_prospective_dispatch_config", changing)
    with pytest.raises(WorkspaceError, match="changed"):
        plan_init(root, today=TODAY)
    assert "# concurrent author" in manifest.read_text()


def test_applied_init_ignores_the_local_sibling_of_a_custom_workflow_file(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text("version: 1\nworkflow_config: custom.yml\n", encoding="utf-8")
    apply_init(plan_init(root, today=TODAY))
    assert "/custom.local.yml" in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert (root / "custom.yml").is_file()


@pytest.mark.parametrize(
    "text",
    [
        "version: 1\ndefaults: &settings {auto_drive: {max_parallel: 3}}\nworkflow: *settings\n",
        "version: 1\ndefaults: &settings {workflow: {auto_drive: {max_parallel: 3}}}\n<<: *settings\n",
    ],
)
def test_init_refuses_aliased_legacy_workflow_keys_without_mutation(tmp_path, text):
    from gw_kernel.workspace.errors import WorkspaceError

    root = tmp_path / "works"
    root.mkdir()
    manifest = root / "workspace.yaml"
    manifest.write_bytes(text.encode())
    with pytest.raises(WorkspaceError, match=r"no longer live in workspace\.yaml"):
        plan_init(root, today=TODAY)
    assert manifest.read_bytes() == text.encode()


@pytest.mark.parametrize(
    "authored,inserted",
    [
        ("{version: 1,}\n", " workflow_config: workflow.yaml"),
        ("{version: 1, topic: t,}\n", " workflow_config: workflow.yaml"),
    ],
)
def test_init_preserves_trailing_commas_in_authored_flow_maps(tmp_path, authored, inserted):
    root = tmp_path / "works"
    root.mkdir()
    manifest = root / "workspace.yaml"
    manifest.write_bytes(authored.encode())
    apply_init(plan_init(root, today=TODAY))
    assert manifest.read_bytes().decode().replace(inserted, "") == authored
    assert plan_init(root, today=TODAY).is_empty


@pytest.mark.parametrize("separator", ["", ",", ", # trailing separator\n"])
def test_init_preserves_flow_mapping_with_aliased_last_value(tmp_path, separator):
    authored = "{version: 1, state_gate: &gate {enabled: true}, read_index: *gate" + separator + "}\n"
    root = tmp_path / "works"
    root.mkdir()
    manifest = root / "workspace.yaml"
    manifest.write_bytes(authored.encode())
    apply_init(plan_init(root, today=TODAY))
    insertion = (" " if separator else ", ") + "workflow_config: workflow.yaml"
    assert manifest.read_bytes().decode().replace(insertion, "") == authored
    assert plan_init(root, today=TODAY).is_empty


_LANE = "/okf/repositories/*/references/git/"


def test_a_fresh_init_ignores_the_clone_directory_in_the_root_gitignore(tmp_path):
    result = _init(tmp_path / "works")
    lines = (result.layout.root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert lines.count(_LANE) == 1


def test_the_lane_line_is_added_once_across_reinits(tmp_path):
    root = tmp_path / "works"
    _init(root)
    _init(root)
    assert (root / ".gitignore").read_text(encoding="utf-8").splitlines().count(_LANE) == 1
    assert plan_init(root, today=TODAY).is_empty


def test_a_pre_lane_root_gitignore_gains_only_the_lane_line(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / ".gitignore").write_text("workspace.local.yaml\n/workflow.local.yaml\n", encoding="utf-8", newline="")
    plan = plan_init(root, today=TODAY)
    write = next(w for w in plan.writes if w.label == ".gitignore")
    assert write.mode == "append"
    assert write.content == _LANE + "\n"


def test_the_lane_line_follows_an_overridden_bundle_dir(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text(
        "version: 1\ninitialized_at: '2026-08-13'\nlayout:\n  bundle_dir: content\n", encoding="utf-8", newline=""
    )
    _init(root)
    lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/content/repositories/*/references/git/" in lines
    assert _LANE not in lines


def test_a_bundle_dir_at_the_root_gets_an_unprefixed_line(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text(
        "version: 1\ninitialized_at: '2026-08-13'\nlayout:\n  bundle_dir: .\n", encoding="utf-8", newline=""
    )
    _init(root)
    lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/repositories/*/references/git/" in lines
    assert not any(line.startswith("/./") for line in lines)


def test_a_bundle_dir_outside_the_root_plans_no_line_and_says_so(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    outside = tmp_path / "elsewhere"
    (root / "workspace.yaml").write_text(
        f"version: 1\ninitialized_at: '2026-08-13'\nlayout:\n  bundle_dir: \"{outside}\"\n",
        encoding="utf-8",
        newline="",
    )
    plan = plan_init(root, today=TODAY)
    assert plan.ok
    assert any("repositories/*/references/git/" in notice and ".gitignore" in notice for notice in plan.notices)
    result = apply_init(plan)
    lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert not any("references/git" in line for line in lines)
    assert any("repositories/*/references/git/" in notice for notice in result.notices)


_FILTER = "repositories/*/references/git/"


def _app_json(root):
    return root / "okf" / ".obsidian" / "app.json"


def test_a_fresh_init_creates_the_obsidian_filter(tmp_path):
    root = tmp_path / "works"
    plan = plan_init(root, today=TODAY)
    assert "+ okf/.obsidian/app.json" in plan.diff().splitlines()
    apply_init(plan)
    text = _app_json(root).read_text(encoding="utf-8")
    assert json.loads(text) == {"userIgnoreFilters": [_FILTER]}
    assert text.endswith("\n")


def test_other_app_json_keys_are_preserved_in_order(tmp_path):
    root = tmp_path / "works"
    _app_json(root).parent.mkdir(parents=True)
    _app_json(root).write_text(
        '{"vimMode": true, "userIgnoreFilters": ["private/"], "theme": "dark"}', encoding="utf-8", newline=""
    )
    _init(root)
    data = json.loads(_app_json(root).read_text(encoding="utf-8"))
    assert list(data) == ["vimMode", "userIgnoreFilters", "theme"]
    assert data["userIgnoreFilters"] == ["private/", _FILTER]
    assert data["vimMode"] is True and data["theme"] == "dark"


def test_non_ascii_values_in_other_keys_stay_literal(tmp_path):
    root = tmp_path / "works"
    _app_json(root).parent.mkdir(parents=True)
    _app_json(root).write_text('{"vaultName": "café"}', encoding="utf-8", newline="")
    _init(root)
    text = _app_json(root).read_text(encoding="utf-8")
    assert "café" in text and "\\u00e9" not in text


def test_a_missing_filters_key_is_added(tmp_path):
    root = tmp_path / "works"
    _app_json(root).parent.mkdir(parents=True)
    _app_json(root).write_text('{"vimMode": true}\n', encoding="utf-8", newline="")
    _init(root)
    expected = {"vimMode": True, "userIgnoreFilters": [_FILTER]}
    assert json.loads(_app_json(root).read_text(encoding="utf-8")) == expected


def test_an_existing_entry_plans_nothing(tmp_path):
    root = tmp_path / "works"
    _init(root)
    before = _app_json(root).read_bytes()
    assert not any(w.label.endswith("app.json") for w in plan_init(root, today=TODAY).writes)
    _init(root)
    assert _app_json(root).read_bytes() == before


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b"{not json", "not valid JSON"),
        (b"[1, 2]", "not a JSON object"),
        (b'{"userIgnoreFilters": null}', "userIgnoreFilters is not a list"),
        (b'{"userIgnoreFilters": "x/"}', "userIgnoreFilters is not a list"),
        (b"\xff\xfe{}", "not valid JSON"),
    ],
)
def test_an_unusable_app_json_is_a_notice_not_a_failure(tmp_path, raw, reason):
    root = tmp_path / "works"
    _app_json(root).parent.mkdir(parents=True)
    _app_json(root).write_bytes(raw)
    plan = plan_init(root, today=TODAY)
    assert plan.ok
    assert not any(w.label.endswith("app.json") for w in plan.writes)
    notice = next(n for n in plan.notices if "app.json" in n)
    assert notice.startswith("! ") and reason in notice and f'add "{_FILTER}" to userIgnoreFilters by hand' in notice
    result = apply_init(plan)
    assert _app_json(root).read_bytes() == raw
    assert notice in result.notices


def test_the_obsidian_file_follows_an_overridden_bundle_dir(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text(
        "version: 1\ninitialized_at: '2026-08-13'\nlayout:\n  bundle_dir: content\n", encoding="utf-8", newline=""
    )
    _init(root)
    assert (root / "content" / ".obsidian" / "app.json").is_file()
    assert not (root / ".obsidian").exists()


def test_the_root_level_obsidian_vault_is_never_touched(tmp_path):
    root = tmp_path / "works"
    (root / ".obsidian").mkdir(parents=True)
    (root / ".obsidian" / "app.json").write_text("{}\n", encoding="utf-8", newline="")
    _init(root)
    assert (root / ".obsidian" / "app.json").read_text(encoding="utf-8") == "{}\n"


def test_init_records_work_schema_provenance(tmp_path: Path) -> None:
    from gw_kernel.workspace import work_schemas as ws

    result = apply_init(plan_init(tmp_path / "w", today=date(2026, 10, 5), topic="P"))
    provenance = ws.declarations_dir_for(result.layout) / ws.PROVENANCE_RELATIVE
    assert provenance.is_file()
    assert any(label.endswith(ws.PROVENANCE_RELATIVE) for label in result.written)
    again = apply_init(plan_init(tmp_path / "w", today=date(2026, 10, 5), topic="P"))
    assert not any(label.endswith(ws.PROVENANCE_RELATIVE) for label in again.written)


# --- workflow_config pointer (D-004) ---


def test_a_new_workspace_points_at_a_seeded_workflow_yaml(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    apply_init(plan_init(root, today=TODAY))
    manifest = YAML(typ="safe").load((root / "workspace.yaml").read_text(encoding="utf-8"))
    assert manifest["workflow_config"] == "workflow.yaml"
    assert "workflow" not in manifest
    assert (root / "workflow.yaml").read_text(encoding="utf-8") == SEED_DISPATCH_TEXT
    assert not (root / "dispatch.yaml").exists()
    assert "/workflow.local.yaml" in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/dispatch.local.yaml" not in (root / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_an_existing_dispatch_yaml_pointer_and_file_are_left_alone(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "workspace.yaml").write_text("version: 1\nworkflow_config: dispatch.yaml\n", encoding="utf-8", newline="")
    (root / "dispatch.yaml").write_text("pipeline: {}\n", encoding="utf-8", newline="")
    before = {name: (root / name).read_bytes() for name in ("workspace.yaml", "dispatch.yaml")}
    apply_init(plan_init(root, today=TODAY))
    assert {name: (root / name).read_bytes() for name in before} == before
    assert not (root / "workflow.yaml").exists()
    assert "/dispatch.local.yaml" in (root / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_a_workspace_with_neither_key_gets_the_pointer_and_keeps_an_existing_workflow_yaml(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "workspace.yaml").write_text("version: 1\n# keep me\ntopic: t\n", encoding="utf-8", newline="")
    (root / "workflow.yaml").write_text("workflow:\n  auto_drive:\n    max_parallel: 3\n", encoding="utf-8", newline="")
    authored = (root / "workflow.yaml").read_bytes()
    apply_init(plan_init(root, today=TODAY))
    assert (root / "workspace.yaml").read_text(
        encoding="utf-8"
    ) == "version: 1\n# keep me\ntopic: t\nworkflow_config: workflow.yaml\n"
    assert (root / "workflow.yaml").read_bytes() == authored


@pytest.mark.parametrize(
    ("manifest", "local", "pattern"),
    [
        ("version: 1\nworkflow:\n  dispatch_rules: dispatch.yaml\n", None, r"workflow\.dispatch_rules is replaced"),
        (
            "version: 1\nworkflow_config: workflow.yaml\nworkflow:\n  auto_drive:\n    max_parallel: 4\n",
            None,
            r"no longer live in workspace\.yaml",
        ),
        (
            "version: 1\nworkflow_config: workflow.yaml\n",
            "workflow:\n  gate:\n    max_concurrent: 2\n",
            r"no longer live in workspace\.local\.yaml",
        ),
    ],
)
def test_bootstrap_refuses_a_workspace_carrying_legacy_keys(
    tmp_path: Path, manifest: str, local: str | None, pattern: str
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "workspace.yaml").write_text(manifest, encoding="utf-8", newline="")
    if local is not None:
        (root / "workspace.local.yaml").write_text(local, encoding="utf-8", newline="")
    before = (root / "workspace.yaml").read_bytes()
    with pytest.raises(WorkspaceError, match=pattern):
        plan_init(root, today=TODAY)
    assert (root / "workspace.yaml").read_bytes() == before


def test_a_local_sibling_outside_the_root_is_a_notice_not_a_gitignore_line(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    outside = tmp_path / "shared" / "wf.yaml"
    outside.parent.mkdir()
    outside.write_text("pipeline: {}\n", encoding="utf-8", newline="")
    (root / "workspace.yaml").write_text(f"version: 1\nworkflow_config: {outside}\n", encoding="utf-8", newline="")
    plan = plan_init(root, today=TODAY)
    assert any(
        notice.startswith(f"! Local dispatch path: {outside.with_name('wf.local.yaml')}") for notice in plan.notices
    )


def test_an_empty_manifest_is_refused_not_given_a_pointer(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "workspace.yaml").write_text("", encoding="utf-8", newline="")
    with pytest.raises(WorkspaceError, match="must hold a mapping"):
        plan_init(root, today=TODAY)


def test_an_insertion_that_would_change_authored_settings_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    authored = "version: 1\ntopic: |\n  a\n  b"
    (root / "workspace.yaml").write_text(authored, encoding="utf-8", newline="")
    with pytest.raises(WorkspaceError, match="cannot insert workflow_config without changing authored settings"):
        plan_init(root, today=TODAY)
    assert (root / "workspace.yaml").read_text(encoding="utf-8") == authored


def test_agents_md_names_the_configured_workflow_file_and_a_second_plan_is_empty(tmp_path):
    root = tmp_path / "works"
    root.mkdir()
    (root / "workspace.yaml").write_text("version: 1\nworkflow_config: dispatch.yaml\n", encoding="utf-8", newline="")

    apply_init(plan_init(root, today=TODAY))

    agents = (root / "AGENTS.md").read_text(encoding="utf-8")
    texts = [agents] + [p.read_text(encoding="utf-8") for p in sorted((root / ".gw" / "conventions").iterdir())]
    everything = "\n".join(texts)
    assert "dispatch.yaml" in everything
    assert "dispatch.local.yaml" in everything
    assert "workflow.yaml" not in everything
    assert "workflow.local.yaml" not in everything
    assert plan_init(root, today=TODAY).is_empty
