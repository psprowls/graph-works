from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from okf_io import load
from work_helpers import make_item
from work_tracker_okf.dependencies import DependencyEdge
from work_tracker_okf.filing import AFFECTS_HINT, FilingSeed, apply, compose_basename, plan_filing, slugify
from work_tracker_okf.init import install_bundle

TODAY = date(2026, 8, 22)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    install_bundle(root, today=TODAY, dry_run=False)
    return root


def seed(**overrides: object) -> FilingSeed:
    values: dict[str, object] = {
        "type": "Feature",
        "title": "Child",
        "description": "d",
        "on": TODAY,
        "affects": ("packages/work-tracker-okf",),
    }
    values.update(overrides)
    return FilingSeed(**values)  # type: ignore[arg-type]


def test_slugify_lowercases_and_collapses() -> None:
    assert slugify("The Filing Writer!") == "the-filing-writer"
    assert slugify("!!!") == "untitled"


@pytest.mark.parametrize(
    ("type_name", "expected"),
    [
        ("Release", "release-one-two"),
        ("Epic", "epic-one-two"),
        ("Feature", "feature-one-two"),
        ("Bug", "bug-one-two"),
        ("TechDebt", "tech-debt-one-two"),
        ("TestGap", "test-gap-one-two"),
        ("Spike", "spike-one-two"),
    ],
)
def test_compose_basename_is_date_free(type_name: str, expected: str) -> None:
    basename, warnings = compose_basename(type_name, "One Two")
    assert basename == expected
    assert warnings == ()


def test_compose_basename_preserves_the_word_warning_policy() -> None:
    five, kept = compose_basename("Feature", "one two three four five")
    seven, truncated = compose_basename("Feature", "one two three four five six seven")
    assert five == "feature-one-two-three-four-five"
    assert "5 words kept" in kept[0]
    assert seven == "feature-one-two-three-four-five-six"
    assert "truncated to 6" in truncated[0]


def test_filing_a_parent_creates_owned_lanes_and_no_hierarchy_frontmatter(vault, section_set):
    plan = plan_filing(
        vault,
        (),
        FilingSeed(type="Epic", title="Bundle migration", description="d", on=TODAY),
        section_set,
    )
    assert plan.path == "work/epic-bundle-migration"
    assert "parent" not in plan.frontmatter and "children" not in plan.frontmatter
    assert set(plan.required_directories) == {
        "work/epic-bundle-migration/references",
        "work/epic-bundle-migration/children",
    }
    assert set(plan.required_indexes) == {
        "work/epic-bundle-migration/children/index.md",
    }


def test_child_filing_uses_the_parent_active_lane(vault: Path, section_set) -> None:
    parent = make_item("release-r1/children/epic-migration", type="Epic")
    plan = plan_filing(vault, (parent,), seed(parent_path=parent.path), section_set)
    assert plan.path == f"{parent.path}/children/feature-child"
    assert "parent" not in plan.frontmatter


def test_name_overrides_the_title_for_the_basename(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(title="Display title", name="stable identity"), section_set)
    assert plan.path == "work/feature-stable-identity"


def test_optional_release_and_common_fields_are_written(vault: Path, section_set) -> None:
    plan = plan_filing(
        vault,
        (),
        seed(
            type="Release",
            version="1.2.3",
            target_date=date(2026, 9, 1),
            effort="large",
            blast_radius="system",
            owner="human:pat",
            tags=("release",),
        ),
        section_set,
    )
    assert plan.frontmatter["version"] == "1.2.3"
    assert plan.frontmatter["target_date"] == date(2026, 9, 1)
    assert plan.frontmatter["work_status"] == "open"
    assert "workflow" + "_status" not in plan.frontmatter


@pytest.mark.parametrize("change", [{"version": "1.2.3"}, {"target_date": date(2026, 9, 1)}])
def test_version_and_target_date_are_refused_for_anything_but_a_release(change, vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), replace(seed(type="Feature"), **change), section_set)
    assert plan.refusal == "invalid-release-field"
    assert "apply only to a Release" in plan.detail


def test_optional_empty_fields_are_omitted(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(affects=(), tags=()), section_set)
    for key in ("name", "parent", "parent_path", "depends_on", "sources", "version", "target_date"):
        assert key not in plan.frontmatter


def test_dependency_edges_serialize_as_complete_path_mappings(vault: Path, section_set) -> None:
    dependency = make_item("bug-prerequisite")
    edge = DependencyEdge(dependency.path, "execute", "resolved")
    plan = plan_filing(vault, (dependency,), seed(depends_on=(edge,)), section_set)
    assert plan.frontmatter["depends_on"] == (
        {"path": "work/bug-prerequisite", "blocks": "execute", "needs": "resolved"},
    )


@pytest.mark.parametrize(
    ("items", "change", "refusal"),
    [
        ((), {"parent_path": "work/missing"}, "unknown-parent"),
        ((make_item("bug-parent", type="Bug"),), {"parent_path": "work/bug-parent"}, "invalid-parent-type"),
        (
            (make_item("epic-done", type="Epic", work_status="resolved"),),
            {"parent_path": "work/epic-done"},
            "inactive-parent",
        ),
        (
            (),
            {"depends_on": (DependencyEdge("work/missing", "execute", "resolved"),)},
            "unknown-dependency",
        ),
        (
            (make_item("epic-parent", type="Epic"),),
            {
                "parent_path": "work/epic-parent",
                "depends_on": (DependencyEdge("work/epic-parent", "execute", "resolved"),),
            },
            "invalid-dependency",
        ),
    ],
)
def test_graph_refusals_are_data(items, change, refusal, vault: Path, section_set) -> None:
    assert plan_filing(vault, items, replace(seed(), **change), section_set).refusal == refusal


def test_release_children_are_refused(vault: Path, section_set) -> None:
    parent = make_item("release-parent", type="Release")
    plan = plan_filing(vault, (parent,), seed(type="Release", parent_path=parent.path), section_set)
    assert plan.refusal == "root-only-child"


def test_destination_page_and_directory_collisions_are_distinct(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(), section_set)
    plan.target.parent.mkdir(parents=True, exist_ok=True)
    plan.target.write_text("authored", encoding="utf-8")
    assert plan_filing(vault, (), seed(), section_set).refusal == "page-exists"
    plan.target.unlink()
    plan.owned_directory.mkdir(parents=True)
    assert plan_filing(vault, (), seed(), section_set).refusal == "directory-exists"


def test_apply_creates_scaffolding_but_does_not_register_gitkeep(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(type="Epic", title="Migration"), section_set)
    target = apply(plan)
    document = load(target)
    assert (plan.owned_directory / "references" / ".gitkeep").is_file()
    assert (plan.owned_directory / "children" / "index.md").is_file()
    assert not (plan.owned_directory / "children" / "_archive").exists()
    assert "sources" not in document.fm_data()


def test_a_newly_filed_parent_seeds_an_empty_lane_index_with_no_markers(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(type="Epic", title="Migration"), section_set)
    apply(plan)
    assert (plan.owned_directory / "children" / "index.md").read_text(encoding="utf-8") == ""
    assert not (plan.owned_directory / "children" / "_archive").exists()


def test_apply_a_leaf_creates_no_child_lane(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(type="Bug"), section_set)
    apply(plan)
    assert (plan.owned_directory / "references" / ".gitkeep").is_file()
    assert not (plan.owned_directory / "children").exists()


def test_apply_rechecks_collisions(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(), section_set)
    plan.owned_directory.mkdir(parents=True)
    with pytest.raises(FileExistsError):
        apply(plan)
    assert not plan.target.exists()


def test_filing_writes_repo_after_owner(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(owner="pat", repo="ui"), section_set)
    assert plan.refusal is None
    assert plan.frontmatter["repo"] == "ui"
    page = apply(plan)
    text = page.read_text(encoding="utf-8")
    assert "owner: pat\nrepo: ui\n" in text


def test_filing_omits_repo_when_unset(vault: Path, section_set) -> None:
    assert "repo" not in plan_filing(vault, (), seed(), section_set).frontmatter


TWO = {"graph-works": "/src/gw", "gw-ui": "/src/gw-ui"}


def test_unknown_repo_is_refused_listing_name_path_pairs(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(repo="nope", declared_repos=TWO), section_set)
    assert plan.refusal == "unknown-repo"
    assert "'nope'" in plan.detail
    assert "graph-works → /src/gw, gw-ui → /src/gw-ui" in plan.detail
    assert plan.frontmatter == {}


def test_unknown_repo_with_nothing_declared_says_none(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(repo="nope", declared_repos={}), section_set)
    assert plan.refusal == "unknown-repo"
    assert plan.detail.endswith("declared: none")


def test_declared_repo_files_without_warning(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(repo="gw-ui", declared_repos=TWO), section_set)
    assert plan.refusal is None
    assert plan.frontmatter["repo"] == "gw-ui"
    assert not any(w.startswith("repo unresolved:") for w in plan.warnings)


def test_root_item_in_two_repo_workspace_warns(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(declared_repos=TWO), section_set)
    assert plan.refusal is None
    [warning] = [w for w in plan.warnings if w.startswith("repo unresolved:")]
    assert warning == (
        "repo unresolved: workspace declares 2 repositories "
        "(graph-works → /src/gw, gw-ui → /src/gw-ui) and neither work/feature-child "
        "nor its parents set repo:; pass --repo <name>"
    )


def test_ancestor_repo_suppresses_the_warning(vault: Path, section_set) -> None:
    root = make_item("epic-root", type="Epic", repo="gw-ui")
    mid = make_item("epic-root/children/epic-mid", type="Epic", ancestor_paths=(root.path,))
    plan = plan_filing(vault, (root, mid), seed(parent_path=mid.path, declared_repos=TWO), section_set)
    assert plan.refusal is None
    assert "repo" not in plan.frontmatter
    assert not any(w.startswith("repo unresolved:") for w in plan.warnings)


def test_malformed_ancestor_repo_counts_as_absent(vault: Path, section_set) -> None:
    # A malformed `repo:` projects as `repo=None` plus an `invalid_optional_fields` entry.
    parent = make_item("epic-bad", type="Epic", repo=None, invalid_optional_fields=("repo",))
    plan = plan_filing(vault, (parent,), seed(parent_path=parent.path, declared_repos=TWO), section_set)
    assert any(w.startswith("repo unresolved:") for w in plan.warnings)


def test_one_declared_repo_never_warns(vault: Path, section_set) -> None:
    one = {"graph-works": "/src/gw"}
    assert not any(
        w.startswith("repo unresolved:") for w in plan_filing(vault, (), seed(declared_repos=one), section_set).warnings
    )
    assert plan_filing(vault, (), seed(repo="graph-works", declared_repos=one), section_set).refusal is None


def test_declared_repos_none_skips_every_repository_check(vault: Path, section_set) -> None:
    plan = plan_filing(vault, (), seed(repo="anything"), section_set)
    assert plan.refusal is None
    assert plan.frontmatter["repo"] == "anything"
    assert plan.warnings == ()


def test_a_nested_leaf_filed_without_affects_gets_the_hint(vault: Path, section_set) -> None:
    parent = make_item("epic-e", type="Epic")
    plan = plan_filing(vault, (parent,), seed(parent_path=parent.path, type="Bug", affects=()), section_set)
    assert plan.refusal is None
    assert AFFECTS_HINT in plan.warnings


@pytest.mark.parametrize(
    ("parent_type", "type_", "affects", "nested"),
    [
        ("Epic", "Bug", ("packages/work-tracker-okf",), True),
        ("Epic", "Bug", ("gw:workspace",), True),
        ("Release", "Epic", (), True),
        (None, "Feature", (), False),
    ],
)
def test_no_hint_when(vault: Path, section_set, parent_type, type_, affects, nested) -> None:
    items = (make_item("parent-p", type=parent_type),) if nested else ()
    parent_path = items[0].path if nested else None
    plan = plan_filing(vault, items, seed(parent_path=parent_path, type=type_, affects=affects), section_set)
    assert plan.refusal is None
    assert AFFECTS_HINT not in plan.warnings


def _archive_page(vault: Path, basename: str) -> None:
    archive = vault / "work" / "_archive"
    archive.mkdir(parents=True, exist_ok=True)
    (archive / f"{basename}.md").write_text("archived", encoding="utf-8")


@pytest.mark.parametrize("held_by", ["page", "directory"])
def test_a_top_level_name_held_by_an_archived_item_is_refused(held_by: str, vault: Path, section_set) -> None:
    if held_by == "page":
        _archive_page(vault, "feature-child")
        held = "work/_archive/feature-child.md"
    else:
        (vault / "work" / "_archive" / "feature-child").mkdir(parents=True)
        held = "work/_archive/feature-child/"
    plan = plan_filing(vault, (), seed(), section_set)
    assert plan.refusal == "name-archived"
    assert held in plan.detail
    assert "--name child-2" in plan.detail


def test_the_suggested_name_is_free_in_both_lanes(vault: Path, section_set) -> None:
    _archive_page(vault, "feature-child")
    (vault / "work" / "feature-child-2.md").write_text("live", encoding="utf-8")
    (vault / "work" / "feature-child-3").mkdir()
    _archive_page(vault, "feature-child-4")
    (vault / "work" / "_archive" / "feature-child-5").mkdir()
    assert "--name child-6" in plan_filing(vault, (), seed(), section_set).detail


def test_the_suggested_name_survives_the_word_cap(vault: Path, section_set) -> None:
    _archive_page(vault, "tech-debt-one-two-three-four-five-six")
    refused = plan_filing(vault, (), seed(type="TechDebt", name="one two three four five six seven"), section_set)
    assert "--name one-two-three-four-five-2" in refused.detail
    retried = plan_filing(vault, (), seed(type="TechDebt", name="one-two-three-four-five-2"), section_set)
    assert retried.refusal is None
    assert retried.path == "work/tech-debt-one-two-three-four-five-2"


def test_a_child_may_reuse_an_archived_top_level_name(vault: Path, section_set) -> None:
    _archive_page(vault, "feature-child")
    parent = make_item("work/epic-parent", type="Epic")
    plan = plan_filing(vault, (parent,), seed(parent_path=parent.path), section_set)
    assert plan.refusal is None
    assert plan.path == "work/epic-parent/children/feature-child"
