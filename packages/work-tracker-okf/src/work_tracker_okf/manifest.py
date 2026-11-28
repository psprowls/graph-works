"""The read-only manifest of one work-item tree and its authored artifacts.

A whole-item ingest walks an item and every descendant, reading each one's
allow-listed managed artifacts (:data:`paths.INGESTED_ARTIFACTS`) in read
order. This module answers *what* there is to read; it reads nothing but
``Path.is_file()``.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from work_tracker_okf.items import WorkItem
from work_tracker_okf.paths import INGESTED_ARTIFACTS, MANAGED_ARTIFACTS, ArtifactRef, artifact_ref
from work_tracker_okf.snapshot import WorkSnapshot, as_snapshot


@dataclass(frozen=True, slots=True)
class ManifestArtifact:
    """One allow-listed managed artifact present on disk; ``ref.rel`` is bundle-relative."""

    source_id: str
    ref: ArtifactRef


@dataclass(frozen=True, slots=True)
class ManifestNode:
    """One item in the manifest tree, its present artifacts, and its ordered children."""

    path: str
    page: str
    type: str
    title: str
    work_status: str
    phase: str | None
    archived: bool
    artifacts: tuple[ManifestArtifact, ...]
    children: tuple[ManifestNode, ...]

    def walk(self) -> Iterator[ManifestNode]:
        """Pre-order: this node, then each child's walk in order."""
        yield self
        for child in self.children:
            yield from child.walk()


def _artifacts(bundle_root: Path, item_path: str) -> tuple[ManifestArtifact, ...]:
    refs = (artifact_ref(item_path, MANAGED_ARTIFACTS[source_id]) for source_id in INGESTED_ARTIFACTS)
    return tuple(
        ManifestArtifact(source_id=ref.source_id, ref=ref)
        for ref in refs
        if ref.source_id is not None and ref.path(bundle_root).is_file()
    )


def _ordered(children: tuple[WorkItem, ...]) -> tuple[WorkItem, ...]:
    """Stable topological order over sibling ``depends_on`` edges (dependency first).

    Siblings are taken in path order and each one's sibling dependencies are
    placed immediately ahead of it, so an unconstrained sibling keeps its path
    position. Edges to non-siblings are ignored. Kahn's algorithm decides which
    siblings are orderable; those left on (or behind) a cycle follow in path
    order.
    """
    by_path = {child.path: child for child in children}
    needs = {
        path: sorted({e.path for e in child.dependency_edges if e.path in by_path} - {path})
        for path, child in by_path.items()
    }
    dependents: dict[str, list[str]] = {path: [] for path in by_path}
    for path, blockers in needs.items():
        for blocker in blockers:
            dependents[blocker].append(path)
    pending = {path: len(blockers) for path, blockers in needs.items()}
    ready = [path for path, count in pending.items() if count == 0]
    orderable: set[str] = set()
    while ready:
        path = ready.pop()
        orderable.add(path)
        for dependent in dependents[path]:
            pending[dependent] -= 1
            if pending[dependent] == 0:
                ready.append(dependent)

    order: list[str] = []
    placed: set[str] = set()

    def place(path: str) -> None:
        if path in placed:
            return
        placed.add(path)
        for blocker in needs[path]:
            place(blocker)
        order.append(path)

    for path in sorted(orderable):
        place(path)
    order.extend(sorted(path for path in by_path if path not in orderable))
    return tuple(by_path[path] for path in order)


def _node(snapshot: WorkSnapshot, item: WorkItem, bundle_root: Path) -> ManifestNode:
    return ManifestNode(
        path=item.path,
        page=item.page_path,
        type=item.type,
        title=item.title,
        work_status=item.work_status,
        phase=item.phase,
        archived=item.archived,
        artifacts=_artifacts(bundle_root, item.path),
        children=tuple(_node(snapshot, child, bundle_root) for child in _ordered(snapshot.child_items(item.path))),
    )


def item_manifest(items: Sequence[WorkItem], bundle_root: Path, path: str) -> ManifestNode | None:
    """The manifest tree rooted at *path*, or ``None`` when *path* is not an item."""
    snapshot = as_snapshot(items)
    item = snapshot.by_path.get(path)
    return None if item is None else _node(snapshot, item, bundle_root)


__all__ = ["ManifestArtifact", "ManifestNode", "item_manifest"]
