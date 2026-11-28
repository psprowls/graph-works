"""`gw work ingest-brief`: what one whole-item ingest reads, and whether it may.

A whole-item ingest covers a **top-level terminal** work item and every
descendant, producing one `Source` page whose `origin` is the root's
canonical path. This module composes the work-item manifest
(`work_tracker_okf.manifest`) with Source-page state (`doc_wiki_okf.sources`),
which is why it lives in band 3: the two band-2 lanes may not import each
other.

Read-only, and refusals are data: an item that may not be ingested on its own
yields an `IngestBrief` whose `refusal` names why, never an exception.
`refusal_for` is the decision alone, over a bare work snapshot and free of
any Source-page concern, so the ingest queue can reuse it. `source_origins`
lives here, not in `commands`, so that `commands.run_ingest_queue` can import
this module without a cycle.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Protocol

from doc_wiki_okf.sources import SOURCE_TYPE, normalize_origin, page_target
from gw_kernel.read_session import open_read_session
from gw_kernel.workspace.layout import WorkspaceLayout
from work_tracker_okf.items import IGNORE, WorkItem
from work_tracker_okf.manifest import ManifestNode, item_manifest
from work_tracker_okf.paths import parse_item_path
from work_tracker_okf.snapshot import WorkSnapshot, as_snapshot
from work_tracker_okf.vocabulary import TERMINAL_STATUSES

IngestBriefRefusal = Literal["unknown-item", "not-top-level", "not-terminal", "descendants-open", "nothing-resolved"]

_RESOLVED = "resolved"
_DEFAULT_BUNDLE_DIR_NAME = "okf"
_PAGE_SUFFIX = ".md"
_WORK_PREFIX = "work/"
_ARCHIVE_PREFIX = "work/_archive/"


class SourceRow(Protocol):
    """Frontmatter fields consumed from the read session's member rows."""

    @property
    def id(self) -> str: ...

    @property
    def kind(self) -> str: ...

    @property
    def type(self) -> str | None: ...

    @property
    def fm(self) -> Mapping[str, object] | None: ...


def source_origins(rows: Iterable[SourceRow], bundle_dir: Path) -> Mapping[str, str]:
    """Every normalized `origin` some `Source` row carries, mapped to that page.

    The value is the Source page's bundle-relative member path. When two pages
    carry one origin, the first in member-path order wins, so the answer does
    not depend on row order. Rows that are not `Source` concepts, or whose
    `origin` is absent, empty or not a string, contribute nothing.
    """
    found: dict[str, str] = {}
    for row in sorted(rows, key=lambda row: row.id):
        if row.kind != "concept" or row.type != SOURCE_TYPE or row.fm is None:
            continue
        stored = row.fm.get("origin")
        if isinstance(stored, str) and stored:
            found.setdefault(normalize_origin(stored, bundle_dir), row.id)
    return MappingProxyType(found)


@dataclass(frozen=True, slots=True)
class IngestBrief:
    """One whole-item ingest brief, or the refusal that stops it.

    `requested` is the argument as given; `path` its normalized item path
    (`None` when it does not parse as one). `root` is the top-most ancestor of
    `path`. On a refusal `manifest`, `origin`, `existing_source` and
    `suggested_summary_path` are `None` and `word_counts` is empty;
    `open_paths` lists the non-terminal descendants for `descendants-open`.
    `word_counts` is keyed by bundle-relative file path (each item page and
    each listed artifact) and counts whitespace-separated words.
    """

    requested: str
    path: str | None
    root: str | None
    refusal: IngestBriefRefusal | None
    detail: str | None
    manifest: ManifestNode | None
    origin: str | None
    existing_source: str | None
    suggested_summary_path: str | None
    word_counts: Mapping[str, int]
    open_paths: tuple[str, ...] = ()


def normalize_item_argument(value: str, *, bundle_dir_name: str = _DEFAULT_BUNDLE_DIR_NAME) -> str:
    """*value* as an extensionless bundle-relative path.

    Strips surrounding whitespace, a leading `/`, a leading
    `<bundle_dir_name>/` (the workspace's configured bundle directory, `okf`
    by default) and a trailing `.md`, so `okf/work/x.md`, `/work/x` and
    `work/x` all name `work/x`.
    """
    path = value.strip().lstrip("/")
    path = path.removeprefix(f"{bundle_dir_name}/")
    return path.removesuffix(_PAGE_SUFFIX)


def _resolve_archived(snapshot: WorkSnapshot, path: str) -> str:
    """*path*, or its `work/_archive/` form when only that one exists.

    An `origin` is archive-free by design, so users type the archive-free
    path of an item that has since been archived. A live item always wins;
    anything else (an already-archived path, a non-item path, a path with no
    archived namesake) is returned unchanged.
    """
    if path in snapshot.by_path or not path.startswith(_WORK_PREFIX) or path.startswith(_ARCHIVE_PREFIX):
        return path
    archived = _ARCHIVE_PREFIX + path.removeprefix(_WORK_PREFIX)
    return archived if archived in snapshot.by_path else path


def _free_summary_path(layout: WorkspaceLayout, slug: str, existing_source: str | None, *, today: date) -> str:
    """The suggested Source page path for *slug*, never a page some other ingest owns.

    The plain path is kept when it is free or is *existing_source* (merge
    mode). Otherwise -- a legacy Source whose title slug matches the item's,
    say -- the slug is suffixed `-2`, `-3`, ... until the path is free, so the
    legacy page is left alone. Reads the filesystem only.
    """
    candidate = page_target(slug, today=today)
    suffix = 1
    while candidate != existing_source and (layout.bundle_dir / candidate).exists():
        suffix += 1
        candidate = page_target(f"{slug}-{suffix}", today=today)
    return candidate


def _root_of(path: str) -> str | None:
    location = parse_item_path(path)
    if location is None:
        return None
    return location.ancestor_paths[0] if location.ancestor_paths else location.path


def _descendants(snapshot: WorkSnapshot, path: str) -> tuple[WorkItem, ...]:
    """Every descendant of *path*, archived trees included, in pre-order.

    No cycle guard: a child's path extends its parent's, so the tree is acyclic.
    """
    found: list[WorkItem] = []
    pending = list(reversed(snapshot.child_items(path)))
    while pending:
        item = pending.pop()
        found.append(item)
        pending.extend(reversed(snapshot.child_items(item.path)))
    return tuple(found)


def has_resolved_descendant(snapshot: Sequence[WorkItem], path: str) -> bool:
    """Whether some descendant of *path*, archived trees included, is `resolved`."""
    return any(child.work_status == _RESOLVED for child in _descendants(as_snapshot(snapshot), path))


def refusal_for(
    snapshot: Sequence[WorkItem], path: str
) -> tuple[IngestBriefRefusal | None, str | None, tuple[str, ...]]:
    """Whether the tree at normalized item *path* may be ingested whole.

    Returns `(refusal, detail, open_paths)`; `(None, None, ())` allows it.
    Checks run in a fixed order: `unknown-item`, `not-top-level`,
    `not-terminal`, `descendants-open`, `nothing-resolved`. A `wontfix` or
    `superseded` root is allowed only when some descendant is `resolved`.
    Unlike `hierarchy.active_nonterminal_descendants`, archived descendants
    are walked too, so an archived tree is judged the same way as a live one.
    """
    items = as_snapshot(snapshot)
    root = _root_of(path)
    item = items.by_path.get(path)
    if root is None or item is None:
        return "unknown-item", f"{path!r} is not a work item", ()
    if root != path:
        return "not-top-level", f"{path} has a parent; ingest its top-level item {root} instead", ()
    if item.work_status not in TERMINAL_STATUSES:
        return "not-terminal", f"work_status {item.work_status!r} is not terminal", ()
    descendants = _descendants(items, path)
    open_paths = tuple(sorted(child.path for child in descendants if child.work_status not in TERMINAL_STATUSES))
    if open_paths:
        return "descendants-open", f"non-terminal descendants: {', '.join(open_paths)}", open_paths
    if item.work_status != _RESOLVED and not any(child.work_status == _RESOLVED for child in descendants):
        return "nothing-resolved", f"{path} is {item.work_status} and no descendant is resolved", ()
    return None, None, ()


def _word_counts(layout: WorkspaceLayout, manifest: ManifestNode) -> Mapping[str, int]:
    counts: dict[str, int] = {}
    for node in manifest.walk():
        for rel in (node.page, *(artifact.ref.rel for artifact in node.artifacts)):
            text = (layout.bundle_dir / rel).read_text(encoding="utf-8", errors="replace")
            counts[rel] = len(text.split())
    return MappingProxyType(counts)


def run_ingest_brief(layout: WorkspaceLayout, path: str, *, today: date) -> IngestBrief:
    """Brief the whole-item ingest of *path*. Never writes.

    An archive-free *path* (`work/x`, the form an `origin` uses) resolves to
    its archived item (`work/_archive/x`) when no live item has that path.
    `today` only dates `suggested_summary_path`, which never names a page
    other than `existing_source`. `existing_source` is the
    Source page whose normalized `origin` is the root's item path; a legacy
    Source keyed on the root's design file is never a merge target.
    """
    normalized = normalize_item_argument(path, bundle_dir_name=layout.bundle_dir.name)
    with open_read_session(layout) as session:
        snapshot = session.work_snapshot()
        normalized = _resolve_archived(as_snapshot(snapshot), normalized)
        item_path = normalized if parse_item_path(normalized) is not None else None
        refusal, detail, open_paths = refusal_for(snapshot, normalized)
        if refusal is not None:
            return IngestBrief(
                requested=path,
                path=item_path,
                root=None if refusal == "unknown-item" else _root_of(normalized),
                refusal=refusal,
                detail=detail,
                manifest=None,
                origin=None,
                existing_source=None,
                suggested_summary_path=None,
                word_counts=MappingProxyType({}),
                open_paths=open_paths,
            )
        origins = source_origins(session.members(kind="concept", type=SOURCE_TYPE, ignore=IGNORE), layout.bundle_dir)
    # refusal_for allowed it, so *normalized* is a top-level item in this snapshot.
    root = normalized
    manifest = item_manifest(snapshot, layout.bundle_dir, root)
    assert manifest is not None
    origin = normalize_origin(str(layout.bundle_dir / root), layout.bundle_dir)
    existing_source = origins.get(origin)
    return IngestBrief(
        requested=path,
        path=item_path,
        root=root,
        refusal=None,
        detail=None,
        manifest=manifest,
        origin=origin,
        existing_source=existing_source,
        suggested_summary_path=_free_summary_path(layout, root.rsplit("/", 1)[-1], existing_source, today=today),
        word_counts=_word_counts(layout, manifest),
    )


__all__ = [
    "IngestBrief",
    "IngestBriefRefusal",
    "SourceRow",
    "has_resolved_descendant",
    "normalize_item_argument",
    "refusal_for",
    "run_ingest_brief",
    "source_origins",
]
