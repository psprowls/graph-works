from pathlib import Path

from work_helpers import make_item
from work_tracker_okf import ManifestNode, item_manifest
from work_tracker_okf.dependencies import DependencyEdge
from work_tracker_okf.items import WorkItem
from work_tracker_okf.paths import INGESTED_ARTIFACTS, MANAGED_ARTIFACTS, NOT_INGESTED_ARTIFACTS


def _touch(root: Path, rel: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x\n", encoding="utf-8")


def _tree(base: str, *, archived: bool = False) -> tuple[WorkItem, ...]:
    epic = f"{base}/epic-e"
    c_a, c_b, c_c = (f"{epic}/children/c-{suffix}" for suffix in "abc")
    grandchild = f"{c_b}/children/g-x"
    return (
        make_item(epic, type="Epic", archived=archived, child_paths=(c_a, c_b, c_c)),
        make_item(
            c_a,
            type="Bug",
            archived=archived,
            parent_path=epic,
            ancestor_paths=(epic,),
            dependency_edges=(DependencyEdge(c_c, "execute", "resolved"),),
        ),
        make_item(c_b, archived=archived, parent_path=epic, ancestor_paths=(epic,), child_paths=(grandchild,)),
        make_item(c_c, type="Bug", archived=archived, parent_path=epic, ancestor_paths=(epic,)),
        make_item(grandchild, type="Bug", archived=archived, parent_path=c_b, ancestor_paths=(epic, c_b)),
    )


def _shape(node: ManifestNode) -> tuple[str, tuple[object, ...]]:
    return (node.path.rsplit("/", 1)[-1], tuple(_shape(child) for child in node.children))


def test_every_managed_artifact_is_classified() -> None:
    assert set(MANAGED_ARTIFACTS) == set(INGESTED_ARTIFACTS) | NOT_INGESTED_ARTIFACTS
    assert not set(INGESTED_ARTIFACTS) & NOT_INGESTED_ARTIFACTS
    assert len(INGESTED_ARTIFACTS) == len(set(INGESTED_ARTIFACTS))


def test_only_allow_listed_artifacts_that_exist_are_listed(tmp_path: Path) -> None:
    item = make_item("work/bug-b", type="Bug", title="B", phase="plan")
    refs = f"{item.path}/references"
    for name in (
        "01-design.md",
        "02-plan.md",
        "03-gate-receipts.md",
        "01-design-transcript.jsonl",
        "guidance-plan.md",
        "asks/x.json",
    ):
        _touch(tmp_path, f"{refs}/{name}")

    node = item_manifest((item,), tmp_path, item.path)

    assert node is not None
    assert [a.source_id for a in node.artifacts] == ["design", "plan"]
    assert [a.ref.rel for a in node.artifacts] == [f"{refs}/01-design.md", f"{refs}/02-plan.md"]
    assert node.artifacts[0].ref.source_id == "design"
    assert (node.path, node.page, node.type, node.title) == (item.path, item.page_path, "Bug", "B")
    assert (node.work_status, node.phase, node.archived) == ("open", "plan", False)


def test_item_with_no_artifacts_has_empty_tuple(tmp_path: Path) -> None:
    item = make_item("work/bug-b", type="Bug")
    node = item_manifest((item,), tmp_path, item.path)
    assert node is not None
    assert node.artifacts == ()
    assert node.children == ()


def test_children_recurse_and_order_by_depends_on_then_path(tmp_path: Path) -> None:
    items = _tree("work")
    node = item_manifest(items, tmp_path, "work/epic-e")

    assert node is not None
    assert _shape(node) == ("epic-e", (("c-c", ()), ("c-a", ()), ("c-b", (("g-x", ()),))))
    assert [n.path.rsplit("/", 1)[-1] for n in node.walk()] == ["epic-e", "c-c", "c-a", "c-b", "g-x"]


def test_a_sibling_with_several_blockers_follows_all_of_them(tmp_path: Path) -> None:
    epic = "work/epic-e"
    c_a, c_b, c_c, c_d = (f"{epic}/children/c-{suffix}" for suffix in "abcd")
    items = (
        make_item(epic, type="Epic", child_paths=(c_a, c_b, c_c, c_d)),
        make_item(
            c_a,
            parent_path=epic,
            dependency_edges=(DependencyEdge(c_d, "execute", "resolved"), DependencyEdge(c_c, "execute", "resolved")),
        ),
        make_item(c_b, parent_path=epic),
        make_item(c_c, parent_path=epic),
        make_item(c_d, parent_path=epic, dependency_edges=(DependencyEdge(c_c, "execute", "resolved"),)),
    )
    node = item_manifest(items, tmp_path, epic)
    assert node is not None
    assert [child.path for child in node.children] == [c_c, c_d, c_a, c_b]


def test_dependency_cycle_falls_back_to_path_order(tmp_path: Path) -> None:
    epic = "work/epic-e"
    c_a, c_b, c_c = (f"{epic}/children/c-{suffix}" for suffix in "abc")
    items = (
        make_item(epic, type="Epic", child_paths=(c_b, c_a, c_c)),
        make_item(c_a, parent_path=epic, dependency_edges=(DependencyEdge(c_b, "execute", "resolved"),)),
        make_item(
            c_b,
            parent_path=epic,
            dependency_edges=(
                DependencyEdge(c_a, "execute", "resolved"),
                DependencyEdge("work/outside", "execute", "resolved"),
            ),
        ),
        make_item(c_c, parent_path=epic),
    )
    node = item_manifest(items, tmp_path, epic)
    assert node is not None
    assert [child.path for child in node.children] == [c_c, c_a, c_b]


def test_archived_tree_walks_like_a_live_one(tmp_path: Path) -> None:
    live = item_manifest(_tree("work"), tmp_path, "work/epic-e")
    archived = item_manifest(_tree("work/_archive", archived=True), tmp_path, "work/_archive/epic-e")

    assert live is not None and archived is not None
    assert _shape(archived) == _shape(live)
    assert all(n.archived and "/_archive/" in n.path for n in archived.walk())


def test_archived_artifacts_resolve_beneath_the_archive(tmp_path: Path) -> None:
    item = make_item("work/_archive/bug-b", type="Bug", archived=True)
    _touch(tmp_path, f"{item.path}/references/04-finish-receipt.md")
    node = item_manifest((item,), tmp_path, item.path)
    assert node is not None
    assert [a.ref.rel for a in node.artifacts] == ["work/_archive/bug-b/references/04-finish-receipt.md"]


def test_unknown_path_returns_none(tmp_path: Path) -> None:
    assert item_manifest((make_item("work/bug-b"),), tmp_path, "work/bug-missing") is None
