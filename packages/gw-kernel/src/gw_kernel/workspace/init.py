"""Workspace init: plan, then apply.

**No `dry_run` flag.** Six shipped writers across two tiers already return a
plan instead — `okf_ext.tables`, `moves`, `sections`, `generators`, and
`work_tracker_okf.filing`, `archive`. This is the seventh and the first at band
3. Not calling `apply_init` *is* the dry run, and a workspace init is exactly
the shape a boolean cannot express: "scaffold and install, but leave the
manifest alone" is a plan you edit, not a flag you pass.

**The acts, in the order `apply_init` performs them:**

1. Directories — `root`, `.gw/` (the config dir), `.gw/cache/`, `okf/`,
   `.gw/worktrees/`.
2. `<config_dir>/.gitignore` — the gitignored members — and `<root>/.gitignore`,
   which ignores `workspace.local.yaml`, the workflow file's `.local` sibling
   (`/workflow.local.yaml` for a new workspace) and the repositories
   lane's clone directories (`/<bundle_dir>/repositories/*/references/git/`), the
   local layers that must never be committed. Both are self-contained inside the workspace; the repo's
   own root `.gitignore` is never edited.
   `<bundle_dir>/.obsidian/app.json` — the repositories lane's clone filter merged into
   `userIgnoreFilters`; an unusable file is a notice, never a refusal.
3. `<root>/workspace.yaml` — created when absent; only a missing `workflow_config`
   pointer is inserted in authored manifests, and a manifest carrying a legacy
   `workflow.*` key is refused. The file the pointer names (`workflow.yaml` for a new
   workspace) seeds the branch relay tail when absent; an existing one is validated
   and preserved. Carries
   the `repositories:`/`ignore:` blocks alongside the four layout overrides
   and provenance -- the workspace's one configuration surface.
4. `<root>/AGENTS.md` via `render_context_file` over the file's existing
   text -- the owner's head above the last verified `## Workspace
   Conventions` line (one the section's ownership sentence follows)
   carried byte for byte, the gw section from that line down regenerated
   whole from the installed template -- and `<root>/CLAUDE.md` as the
   one-line `@AGENTS.md` pointer. Both at `layout.root`, never the repo
   root. An existing file with neither `## Workspace Conventions` nor the
   legacy `## Local Conventions` is kept whole as the head, with a notice.
   Then the convention sub-documents under `<config_dir>/conventions/`, one
   per shipped template, each written when its text differs; a `*.md` there
   that gw no longer ships is deleted when it carries the generated-file
   notice line, and left in place with a notice otherwise -- the notice line
   is the ownership test, so bootstrap never deletes a file it did not
   write. Then `<bundle_dir>/AGENTS.md` and
   `<bundle_dir>/CLAUDE.md` are deleted when present (a previewed `- ` act).
   A pair left at a *repo* root by the pre-D-001 placement rule is not
   touched -- gw cannot tell it from adopted prose -- and is a manual cleanup.
5. `okf_ext.bundle.plan_scaffold` — `index.md`, `log.md`, `tags.yaml`, with
   declaration members routed to `config_dir`.
6. Each installer in `INSTALLERS`.
7. `<cache_dir>/config.json` — the manifest catalog's projection, written
   from the manifest `apply_init` just confirmed on disk. Closes the silent
   dormancy a gitignored, absent projection would otherwise leave every
   fail-open hook and routing check in until someone runs `gw` by hand.

Idempotence surfaces as an **empty plan**, the vocabulary four okf-ext
capabilities already use. Refusals stay `okf_ext.bundle.WriteFailure` data
rather than a new exception type. `today` is injected — core never reads the
clock.
"""

from __future__ import annotations

import json
import os
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, Protocol

import code_wiki_okf.init
import doc_wiki_okf.init
import repositories_okf
import repositories_okf.init
import work_tracker_okf.init
from config_io import PROJECTION_FILENAME, Fingerprint, dotted
from okf_ext.bundle import ApplyResult, ScaffoldPlan, apply, plan_scaffold
from ruamel.yaml import YAML
from ruamel.yaml.nodes import MappingNode
from ruamel.yaml.tokens import FlowEntryToken

from gw_kernel.workspace import anchors
from gw_kernel.workspace.context_seed import (
    CLAUDE_POINTER,
    CONVENTIONS_DIRNAME,
    ContextValues,
    classify_context_file,
    is_generated_convention,
    render_context_file,
    render_convention,
    shipped_conventions,
)
from gw_kernel.workspace.discovery import find_repo_root
from gw_kernel.workspace.dispatch_config import (
    check_dispatch_inputs,
    load_prospective_dispatch_config,
    source_fingerprint,
)
from gw_kernel.workspace.dispatch_projection import write_dispatch_projection
from gw_kernel.workspace.errors import InitError, WorkspaceError
from gw_kernel.workspace.layout import (
    LOCAL_MANIFEST_FILENAME,
    MANIFEST_FILENAME,
    WorkspaceLayout,
    layout_for,
)
from gw_kernel.workspace.manifest import defaults, read, render_initial, workspace_store
from gw_kernel.workspace.pipeline import RELAY_TAIL_SEED
from gw_kernel.workspace.work_schemas import seed_provenance
from gw_kernel.workspace.workflow_file import (
    DEFAULT_WORKFLOW_FILE,
    WORKFLOW_CONFIG_KEY,
    check_legacy_workflow_keys,
)

GITIGNORE_FILENAME = ".gitignore"
AGENTS_FILENAME = "AGENTS.md"
CLAUDE_FILENAME = "CLAUDE.md"

OBSIDIAN_DIRNAME = ".obsidian"
OBSIDIAN_APP_FILENAME = "app.json"
_OBSIDIAN_FILTERS_KEY = "userIgnoreFilters"

_GITIGNORE_HEADER = "# Written by gw-kernel at workspace init.\n"

#: The shared dispatch document's data a new workspace is seeded with.
SEED_DISPATCH: Mapping[str, object] = {
    "pipeline": {"rules": [{"match": {"stage": "finish"}, "prompt_tail": RELAY_TAIL_SEED}]}
}

#: Authored YAML with a commented path/artifacts example, written verbatim.
SEED_DISPATCH_TEXT = (
    "# Workflow configuration for this workspace: dispatch rules, pipeline path and stage artifacts.\n"
    "# Guide: packages/gw-kernel/docs/dispatch-rules.md in the graph-works repository.\n"
    "# Operational settings (auto_drive, gate, workspace_commits) go under a top-level workflow: block.\n"
    "pipeline:\n"
    "  rules:\n"
    "    # The branch relay: a finish worker relays the integration decision to its coordinator.\n"
    "    - match: {stage: finish}\n"
    "      prompt_tail: |-\n" + textwrap.indent(RELAY_TAIL_SEED, " " * 8) + "\n"
    "# Uncomment to change which stages an item walks, or the file a stage leaves:\n"
    "  # path:\n"
    "  #   - name: features-skip-plan\n"
    "  #     match: {type: Feature}\n"
    "  #     stages: [design, execute, finish]\n"
    "  # artifacts:\n"
    "  #   design: {file: 01-design.md}\n"
)


class InstallResult(Protocol):
    """What core reads back from an installer.

    Structural on purpose: `code_wiki_okf.init.BundleInstall` and
    `work_tracker_okf.init.BundleInstall` are two classes with one shape, and
    core has no business preferring either or importing one to annotate the
    other.
    """

    @property
    def ok(self) -> bool: ...

    @property
    def changed(self) -> bool: ...

    def diff(self) -> str: ...


class Installer(Protocol):
    """One tier-3 package's `install_bundle`, as core calls it.

    The first parameter is positional-only and named `bundle_root` here even
    though every shipped `install_bundle` names it `root` — that package's own
    bundle root, not `WorkspaceLayout.root` (the workspace root one level up).
    Every call site below passes `layout.bundle_dir`. Positional-only so the
    name mismatch against the real functions is not a `mypy --strict`
    structural-typing error.
    """

    def __call__(
        self,
        bundle_root: str | Path,
        /,
        *,
        today: date,
        declarations_dir: str | Path | None = None,
        dry_run: bool = True,
    ) -> InstallResult: ...


#: The installers a workspace is born with. A module-level tuple *and* a
#: keyword argument, so a later vertical adds its own package's installer
#: without editing core.
#:
#: `doc_wiki_okf` and `work_tracker_okf` both shipped an asset at
#: `sections/_fragments.yaml` with genuinely different content (`see_also`
#: vs. `plan_table` fragments); `okf_ext.bundle.plan_install` compares owned
#: templates by whole-file bytes, so whichever installer ran second refused
#: the other's file as foreign content. Resolved by renaming each package's
#: fragment file to a unique bundle-relative path
#: (`_fragments.doc_wiki.yaml` / `_fragments.work_tracker.yaml`) — that alone
#: makes `plan_install`'s byte-ownership model and
#: `okf_ext.shape.loader.load_sections`'s key-merge model agree, with no code
#: change to either.
INSTALLERS: tuple[Installer, ...] = (
    code_wiki_okf.init.install_bundle,
    work_tracker_okf.init.install_bundle,
    doc_wiki_okf.init.install_bundle,
    repositories_okf.init.install_bundle,
)


@dataclass(frozen=True, slots=True)
class PlannedWrite:
    """One file init will write -- or, for `mode="delete"`, remove. `label` is
    workspace-relative posix, for reporting; `path` is where it actually
    lands. A delete carries an empty `content` and is only ever planned for
    a path that exists as a file at planning time."""

    label: str
    path: Path
    content: str
    mode: Literal["create", "append", "delete"]


@dataclass(frozen=True, slots=True)
class WorkspacePlan:
    """A preview of initializing one workspace. Writes nothing.

    No installer plans, seeds, or refuses anything under `repositories:`/
    `ignore:` -- those live in `workspace.yaml`, act 3's own write, and
    nothing in `installs` mentions them.
    """

    layout: WorkspaceLayout
    today: date
    directories: tuple[Path, ...]
    writes: tuple[PlannedWrite, ...]
    scaffold: ScaffoldPlan
    installs: tuple[InstallResult, ...]
    installers: tuple[Installer, ...]
    source_fingerprints: Mapping[Path, Fingerprint | None]
    notices: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.scaffold.ok and all(install.ok for install in self.installs)

    @property
    def is_empty(self) -> bool:
        return not (
            self.directories or self.writes or self.scaffold.writes or any(install.changed for install in self.installs)
        )

    def diff(self) -> str:
        """The plan's acts, in `WorkspaceInit.diff()`'s line vocabulary.

        On the plan rather than in the CLI: ADR 2026-08-18-mutation-surfaces-plan requires a plan to be a
        complete artifact the caller can inspect before any write, and a renderer
        living in one caller is not that.

        Refusals come from `scaffold.refusals` — `failed` is the *applied*
        result's field, and a plan has not applied anything yet.

        `index.md`, `log.md` and `tags.yaml` still over-report: every installer previews
        the bundle scaffold against the filesystem as it stands, so a first init
        lists each of those once per installer — five times each, as of the
        four shipped installers plus act 5's own scaffold plan. This is
        staleness, counted honestly: each of those previews is an act the plan
        really does hold, and a renderer that hid it would disagree with the
        plan it renders.
        """
        lines = list(self.notices) + [f"+ {path}/" for path in self.directories]
        lines += [f"- {write.label}" if write.mode == "delete" else f"+ {write.label}" for write in self.writes]
        lines += [f"+ {planned.member}" for planned in self.scaffold.writes]
        lines += [f"= {item.path}" for item in self.scaffold.skipped]
        lines += [f"! {refusal.path}: {refusal.error}" for refusal in self.scaffold.refusals]
        lines += [install.diff() for install in self.installs if install.changed]
        return "\n".join(line for line in lines if line)


@dataclass(frozen=True, slots=True)
class WorkspaceInit:
    """What `apply_init` did. Shares the `changed` / `diff()` vocabulary
    `IndexUpdate`, `LogAppend`, `Migration` and both `BundleInstall`s use:
    `diff()` renders on demand and writes nothing. `deleted` is its own
    field, not a flavour of `written`, so the diff can say `- ` for it."""

    layout: WorkspaceLayout
    created: tuple[Path, ...]
    written: tuple[str, ...]
    deleted: tuple[str, ...]
    scaffold: ApplyResult
    installs: tuple[InstallResult, ...]
    notices: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.scaffold.ok and all(install.ok for install in self.installs)

    @property
    def changed(self) -> bool:
        """False on a re-run, which is the point: an idempotent init that
        reports "changed" every time tells a human nothing."""
        return bool(
            self.created
            or self.written
            or self.deleted
            or self.scaffold.written
            or any(install.changed for install in self.installs)
        )

    def diff(self) -> str:
        lines = list(self.notices) + [f"+ {path}/" for path in self.created]
        lines += [f"+ {label}" for label in self.written]
        lines += [f"- {label}" for label in self.deleted]
        lines += [f"+ {member}" for member in self.scaffold.written]
        lines += [f"= {item.path}" for item in self.scaffold.skipped]
        lines += [f"! {failure.path}: {failure.error}" for failure in self.scaffold.failed]
        lines += [install.diff() for install in self.installs if install.changed]
        return "\n".join(line for line in lines if line)


def _gitignore_write(layout: WorkspaceLayout) -> PlannedWrite | None:
    """`<config_dir>/.gitignore` — the workspace's own, never the repo's.

    Anchored at `layout.config_dir`, wherever it resolves — not a hardcoded
    `GW_DIRNAME`-relative path — so a workspace that overrides `config_dir`
    still gets its `.gitignore` in the right place.

    Created with every entry when absent; when present, only the *missing*
    entries are appended. That makes re-entrance a checked fact rather than a
    property of the file happening to already say the right thing.
    """
    entries = layout.gitignore_entries
    if not entries:
        return None
    path = layout.config_dir / GITIGNORE_FILENAME
    label = f"{layout.config_dir.name}/{GITIGNORE_FILENAME}"
    body = "".join(f"{entry}\n" for entry in entries)
    if not path.exists():
        return PlannedWrite(label=label, path=path, content=_GITIGNORE_HEADER + body, mode="create")
    present = {line.strip() for line in path.read_text(encoding="utf-8").splitlines()}
    missing = "".join(f"{entry}\n" for entry in entries if entry not in present)
    if not missing:
        return None
    return PlannedWrite(label=label, path=path, content=missing, mode="append")


def _lane_gitignore_entry(layout: WorkspaceLayout) -> tuple[str | None, tuple[str, ...]]:
    """The root `.gitignore` line keeping the repositories lane's clones out of git, or a notice.

    Built from `layout.bundle_dir`, so an overridden bundle directory gets the right line. A bundle directory
    outside `layout.root` cannot be reached by a root-anchored line: nothing is planned and the notice says what
    to add by hand.
    """
    try:
        relative = layout.bundle_dir.relative_to(layout.root).as_posix()
    except ValueError:
        pattern = f"{layout.bundle_dir.as_posix()}/{repositories_okf.GITIGNORE_PATTERN}"
        return None, (
            f"! {layout.bundle_dir}: outside the workspace root; "
            f"add {pattern} to that repository's .gitignore (not edited).",
        )
    prefix = "" if relative == "." else f"{relative}/"
    return f"/{prefix}{repositories_okf.GITIGNORE_PATTERN}", ()


def _root_gitignore_write(layout: WorkspaceLayout, extra: tuple[str, ...] = ()) -> PlannedWrite | None:
    """Append only missing local-file ignores, plus *extra*, inside this workspace.

    *extra* carries the workflow file's `.local` line and the lane clone line.

    One write for the file: two `create` writes to one absent path would have the second overwrite the first.
    """
    path = layout.root / GITIGNORE_FILENAME
    entries = (LOCAL_MANIFEST_FILENAME, *extra)
    existing = path.read_bytes().decode("utf-8") if path.exists() else None
    present = set(existing.splitlines()) if existing is not None else set()
    missing = "".join(f"{entry}\n" for entry in entries if entry not in present)
    if not missing:
        return None
    return PlannedWrite(
        GITIGNORE_FILENAME,
        path,
        (_GITIGNORE_HEADER if existing is None else "") + missing,
        "create" if existing is None else "append",
    )


def _obsidian_exclusion_write(layout: WorkspaceLayout) -> tuple[PlannedWrite | None, tuple[str, ...]]:
    """Merge the repositories lane's clone filter into `<bundle_dir>/.obsidian/app.json`.

    The bundle directory is the documented Obsidian vault root. Absent: create the file with the one filter.
    Present: add the key or append the entry, re-dumping with key order preserved, a 2-space indent and a
    trailing newline. Already present: nothing. Unparseable, not an object, or a non-list filter value: no
    write, only a notice, never a refusal. Obsidian's exclusion hides files from search, graph and the
    switcher but still indexes them. `<root>/.obsidian/` is not touched.
    """
    path = layout.bundle_dir / OBSIDIAN_DIRNAME / OBSIDIAN_APP_FILENAME
    label = Path(os.path.relpath(path, layout.root)).as_posix()
    entry = repositories_okf.OBSIDIAN_FILTER
    if not path.exists():
        body = json.dumps({_OBSIDIAN_FILTERS_KEY: [entry]}, indent=2, ensure_ascii=False)
        return PlannedWrite(label, path, body + "\n", "create"), ()

    def notice(reason: str) -> tuple[None, tuple[str, ...]]:
        return None, (f'! {label}: {reason}; add "{entry}" to {_OBSIDIAN_FILTERS_KEY} by hand',)

    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return notice("not valid JSON")
    if not isinstance(data, dict):
        return notice("not a JSON object")
    filters = data.get(_OBSIDIAN_FILTERS_KEY, [])
    if not isinstance(filters, list):
        return notice(f"{_OBSIDIAN_FILTERS_KEY} is not a list")
    if entry in filters:
        return None, ()
    data[_OBSIDIAN_FILTERS_KEY] = [*filters, entry]
    return PlannedWrite(label, path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", "create"), ()


def _insert_workflow_pointer(text: str) -> str:
    """Insert `workflow_config: workflow.yaml` at the top level using source marks; preserve every authored byte."""
    reader = YAML(typ="safe")
    root = reader.compose(text)
    if not isinstance(root, MappingNode):
        raise WorkspaceError("workspace.yaml must hold a mapping")
    newline = "\r\n" if "\r\n" in text else "\n"
    member = f"{WORKFLOW_CONFIG_KEY}: {DEFAULT_WORKFLOW_FILE}"
    if root.flow_style:
        index = root.end_mark.index - 1
        # Composed alias nodes point back to their anchor, so their source
        # marks cannot identify the final value or separator in this mapping.
        preceding = [token for token in reader.scan(text) if token.start_mark.index < index]
        trailing_comma = isinstance(preceding[-1], FlowEntryToken)
        insertion = (" " if trailing_comma else ", " if root.value else "") + member
    else:
        index = root.end_mark.index
        insertion = (newline if index and text[index - 1] != "\n" else "") + member + newline
    return text[:index] + insertion + text[index:]


def _workflow_name(path: Path, root: Path) -> str:
    """*path* relative to the workspace root, posix-style; its bare filename when it lies outside the root."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _workflow_init_writes(
    layout: WorkspaceLayout, manifest_text: str | None
) -> tuple[list[PlannedWrite], Mapping[Path, Fingerprint | None], str | None, tuple[str, ...], tuple[str, str]]:
    """The manifest pointer, the workflow-file seed, and the root `.gitignore` line for its `.local` sibling."""
    store = workspace_store(layout)
    base = YAML(typ="safe").load(manifest_text) if manifest_text is not None else store.read_base_explicit()
    overlay = store.read_overlay_explicit()
    check_legacy_workflow_keys(
        manifest_path=layout.manifest_path,
        base=base,
        local_manifest_path=layout.local_manifest_path,
        overlay=overlay,
    )
    writes: list[PlannedWrite] = []
    if not dotted.has(dotted.merge(base, overlay), WORKFLOW_CONFIG_KEY):
        # Retired-key validation is still performed on both raw layers below.
        text = manifest_text if manifest_text is not None else layout.manifest_path.read_bytes().decode("utf-8")
        updated = _insert_workflow_pointer(text)
        prospective = YAML(typ="safe").load(updated)
        if prospective != {**base, WORKFLOW_CONFIG_KEY: DEFAULT_WORKFLOW_FILE}:
            raise WorkspaceError(
                f"{layout.manifest_path}: cannot insert workflow_config without changing authored settings; "
                f"add workflow_config: {DEFAULT_WORKFLOW_FILE} explicitly"
            )
        base = prospective
        writes.append(PlannedWrite(MANIFEST_FILENAME, layout.manifest_path, updated, "create"))
    elif manifest_text is not None:
        writes.append(PlannedWrite(MANIFEST_FILENAME, layout.manifest_path, manifest_text, "create"))
    config = load_prospective_dispatch_config(layout, base=base, overlay=overlay, seed=dict(SEED_DISPATCH))
    if config.source_fingerprints[config.shared_path] is None:
        label = os.path.relpath(config.shared_path, layout.root)
        writes.append(PlannedWrite(label, config.shared_path, SEED_DISPATCH_TEXT, "create"))
    names = (_workflow_name(config.shared_path, layout.root), _workflow_name(config.local_path, layout.root))
    try:
        relative = config.local_path.resolve().relative_to(layout.root.resolve())
    except ValueError:
        notice = (
            f"! Local dispatch path: {config.local_path}; add /{config.local_path.name} "
            f"to {config.local_path.parent / '.gitignore'} (not edited)."
        )
        return writes, config.source_fingerprints, None, (notice,), names
    return writes, config.source_fingerprints, "/" + relative.as_posix(), (), names


def _workspace_relative(target: Path, root: Path) -> str:
    """*target* as `workspace.yaml`'s `repositories.<name>.path` should carry it.

    Relative to *root* -- the directory `workspace.yaml` itself lives in
    (`layout.manifest_path == layout.root / "workspace.yaml"`), matching
    every reader (`workspace.config.load_workspace_config` resolves a
    declared repo's relative `path`, via `config_from_mapping`, against the
    directory the manifest was read from). Relative rather than absolute
    because the file is committed, so an absolute path would pin the
    workspace to one machine.
    """
    return Path(os.path.relpath(target, start=root)).as_posix()


def _context_writes(layout: WorkspaceLayout, *, values: ContextValues) -> tuple[list[PlannedWrite], tuple[str, ...]]:
    """`<root>/AGENTS.md` and `<root>/CLAUDE.md` -- at `layout.root`, never
    the repo root (D-001 of the unified-context-files item).

    `AGENTS.md` is one `render_context_file` call over its own existing text
    (`None` when absent): the owner's head above the last verified
    `## Workspace Conventions` line is carried byte for byte, and the gw
    section from that line to end of file is regenerated. A file with
    neither that heading nor the legacy `## Local Conventions` is kept whole
    as the head and earns one notice; once written it has the boundary, so
    the notice does not repeat. `CLAUDE.md` is the literal `CLAUDE_POINTER`.
    Both are `mode="create"` with the full text and both are skipped when the
    text on disk already matches -- the same idempotence the gitignore write
    uses, which is what makes a second plan empty.
    """
    writes: list[PlannedWrite] = []
    notices: tuple[str, ...] = ()
    agents_path = layout.root / AGENTS_FILENAME
    # `read_bytes().decode(...)`, not `read_text(...)`: `Path.read_text` has no
    # `newline=` parameter, and its default universal-newline translation would
    # silently turn a CRLF-authored owner head into LF the moment the gw
    # section beneath it actually changes and this write executes.
    existing = agents_path.read_bytes().decode("utf-8") if agents_path.is_file() else None
    if classify_context_file(existing) == "foreign":
        notices = (
            f"! {AGENTS_FILENAME}: existing text kept above `## Workspace Conventions`; "
            "review it and remove anything stale.",
        )
    content = render_context_file(existing, values)
    if content != existing:
        writes.append(PlannedWrite(label=AGENTS_FILENAME, path=agents_path, content=content, mode="create"))
    claude_path = layout.root / CLAUDE_FILENAME
    existing_claude = claude_path.read_bytes().decode("utf-8") if claude_path.is_file() else None
    if existing_claude != CLAUDE_POINTER:
        writes.append(PlannedWrite(label=CLAUDE_FILENAME, path=claude_path, content=CLAUDE_POINTER, mode="create"))
    return writes, notices


def _decoded_or_none(path: Path) -> str | None:
    """*path*'s bytes decoded as UTF-8 (line endings untouched), or `None`
    when they are not valid UTF-8."""
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None


def _convention_writes(layout: WorkspaceLayout, values: ContextValues) -> tuple[list[PlannedWrite], tuple[str, ...]]:
    """The convention sub-documents under `<config_dir>/conventions/`.

    One `mode="create"` write per `shipped_conventions()` name whose on-disk
    text differs from `render_convention`'s (a hand edit is regenerated). A
    `*.md` file directly in that directory that gw does not ship is a
    `mode="delete"` when it carries the generated-file notice line -- a
    document a later gw renamed or dropped -- and otherwise someone else's:
    left in place and reported as a notice. Deterministic: every pass runs
    in name order.

    Bytes that are not UTF-8 cannot carry the notice: a shipped name holding
    them is planned for rewrite like any other difference, and a stray one is
    someone else's. Raises `InitError` for a shipped name occupied by
    something that is not a file (a directory), at plan time rather than
    midway through `apply_init`.
    """
    directory = layout.config_dir / CONVENTIONS_DIRNAME
    prefix = f"{layout.config_dir.name}/{CONVENTIONS_DIRNAME}"
    shipped = shipped_conventions()
    writes: list[PlannedWrite] = []
    notices: list[str] = []
    for name in shipped:
        path = directory / name
        if path.exists() and not path.is_file():
            raise InitError(f"{path}: exists and is not a file; remove it so gw bootstrap can write {name}")
        content = render_convention(name, values)
        existing = _decoded_or_none(path) if path.is_file() else None
        if existing != content:
            writes.append(PlannedWrite(label=f"{prefix}/{name}", path=path, content=content, mode="create"))
    strays = sorted(
        (path for path in directory.glob("*.md") if path.is_file() and path.name not in shipped)
        if directory.is_dir()
        else (),
        key=lambda path: path.name,
    )
    for path in strays:
        label = f"{prefix}/{path.name}"
        text = _decoded_or_none(path)
        if text is not None and is_generated_convention(text):
            writes.append(PlannedWrite(label=label, path=path, content="", mode="delete"))
        else:
            notices.append(f"! {label}: not written by gw bootstrap; left in place.")
    return writes, tuple(notices)


def _stale_bundle_context_deletes(layout: WorkspaceLayout) -> list[PlannedWrite]:
    """`<bundle_dir>/AGENTS.md` and `<bundle_dir>/CLAUDE.md` -- the hand-carried
    bundle-level pair the merged root `AGENTS.md` absorbed. Planned as
    `mode="delete"` only for a path that is a file right now: a directory is
    left alone, and an absent file plans nothing, so a second plan is empty.
    Unconditional on content (D-003): nothing else writes these files, and
    the plan is the preview.

    A pathological manifest can configure `bundle_dir` to resolve to
    `layout.root` itself (e.g. `layout.bundle_dir: .`). In that shape this
    function's target and act 4's `_context_writes` target are the same
    path, and planning a delete here would have `apply_init` write and then
    immediately unlink the file it just wrote, every run. Skip a path that
    coincides with `layout.root / name` -- that file is act 4's, not a stale
    bundle-level pair."""
    deletes: list[PlannedWrite] = []
    for name in (AGENTS_FILENAME, CLAUDE_FILENAME):
        path = layout.bundle_dir / name
        if path == layout.root / name:
            continue
        if path.is_file():
            label = f"{layout.bundle_dir.name}/{name}"
            deletes.append(PlannedWrite(label=label, path=path, content="", mode="delete"))
    return deletes


def plan_init(
    root: str | Path,
    *,
    today: date,
    topic: str | None = None,
    repo_root: str | Path | None = None,
    installers: Sequence[Installer] = INSTALLERS,
) -> WorkspacePlan:
    """Preview an init over *root*, writing nothing.

    An existing `workspace.yaml`'s layout overrides are honored, so a re-plan
    over a customized workspace previews *that* workspace rather than the
    default one. *repo_root* defaults to a `.git` walk-up from *root*; pass it
    explicitly to pin a repo the walk-up would not find.

    Raises `InitError` for a *root* that exists and is not a directory, for a
    system that does not have Windows long-path support enabled, or for a root
    whose filesystem does not support hard links -- the same two requirements
    `_WindowsAnchor` enforces at mutation time, checked here (in the same
    order `_WindowsAnchor.__init__` checks them) so a bootstrapped-but-unusable
    workspace is never created in the first place.
    """
    root = Path(root).expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise InitError(f"{root}: exists and is not a directory")
    if not anchors.long_paths_enabled():
        raise InitError(anchors._long_path_refusal_message())
    if not anchors.hard_links_supported(root):
        raise InitError(anchors._hard_link_refusal_message(root))

    manifest_path = root / MANIFEST_FILENAME
    manifest_inputs = {path: source_fingerprint(path) for path in (manifest_path, root / LOCAL_MANIFEST_FILENAME)}
    manifest = read(manifest_path) if manifest_path.exists() else defaults()
    layout = layout_for(
        root,
        bundle_dir=manifest.bundle_dir,
        config_dir=manifest.config_dir,
        cache_dir=manifest.cache_dir,
        worktrees_dir=manifest.worktrees_dir,
        repo_root=repo_root if repo_root is not None else find_repo_root(root),
    )

    manifest_text = None
    if not layout.manifest_path.exists():
        repositories: dict[str, str] = {}
        if layout.repo_root is not None:
            repositories[layout.repo_root.name] = _workspace_relative(layout.repo_root, layout.root)
        manifest_text = render_initial(
            today=today, topic=topic, repositories=repositories, ignore=layout.scanner_excludes
        )
    workflow_writes, workflow_inputs, local_entry, workflow_notices, workflow_names = _workflow_init_writes(
        layout, manifest_text
    )

    writes: list[PlannedWrite] = []
    gitignore = _gitignore_write(layout)
    if gitignore is not None:
        writes.append(gitignore)
    lane_entry, lane_notices = _lane_gitignore_entry(layout)
    extra = tuple(entry for entry in (local_entry, lane_entry) if entry is not None)
    root_gitignore = _root_gitignore_write(layout, extra)
    if root_gitignore is not None:
        writes.append(root_gitignore)
    obsidian_write, obsidian_notices = _obsidian_exclusion_write(layout)
    if obsidian_write is not None:
        writes.append(obsidian_write)
    writes.extend(workflow_writes)
    values = ContextValues(
        topic=manifest.topic if layout.manifest_path.exists() else topic,
        initialized_at=manifest.initialized_at if layout.manifest_path.exists() else today.isoformat(),
        bundle_dir=layout.bundle_dir.name,
        config_dir=layout.config_dir.name,
        workflow_file=workflow_names[0],
        workflow_local_file=workflow_names[1],
    )
    context_writes, context_notices = _context_writes(layout, values=values)
    writes.extend(context_writes)
    convention_writes, convention_notices = _convention_writes(layout, values)
    writes.extend(convention_writes)
    writes.extend(_stale_bundle_context_deletes(layout))
    notices = (*lane_notices, *obsidian_notices, *workflow_notices, *context_notices, *convention_notices)
    check_dispatch_inputs(manifest_inputs)
    check_dispatch_inputs(workflow_inputs)

    return WorkspacePlan(
        layout=layout,
        today=today,
        directories=tuple(directory for directory in layout.directories if not directory.is_dir()),
        writes=tuple(writes),
        scaffold=plan_scaffold(layout.bundle_dir, today=today, declarations_dir=layout.config_dir),
        installs=tuple(
            installer(
                layout.bundle_dir,
                today=today,
                declarations_dir=layout.config_dir,
                dry_run=True,
            )
            for installer in installers
        ),
        installers=tuple(installers),
        source_fingerprints={
            **{write.path: source_fingerprint(write.path) for write in writes if write.mode != "delete"},
            **workflow_inputs,
        },
        notices=notices,
    )


def apply_init(plan: WorkspacePlan) -> WorkspaceInit:
    """Perform *plan*, in the order the acts have to happen in."""
    check_dispatch_inputs(plan.source_fingerprints)
    for directory in plan.directories:
        directory.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    deleted: list[str] = []
    for write in plan.writes:
        if write.mode == "delete":
            write.path.unlink(missing_ok=True)
            deleted.append(write.label)
            continue
        write.path.parent.mkdir(parents=True, exist_ok=True)
        if write.mode == "create":
            write.path.write_text(write.content, encoding="utf-8", newline="")
        else:
            existing = write.path.read_bytes().decode("utf-8")
            separator = "" if existing.endswith("\n") or not existing else "\n"
            write.path.write_text(existing + separator + write.content, encoding="utf-8", newline="")
        written.append(write.label)

    projection_path = plan.layout.cache_dir / PROJECTION_FILENAME
    before = projection_path.read_bytes() if projection_path.exists() else None
    write_dispatch_projection(plan.layout)
    if projection_path.read_bytes() != before:
        written.append(f"{plan.layout.cache_dir.name}/{PROJECTION_FILENAME}")

    scaffold = apply(plan.scaffold)
    installs = tuple(
        installer(
            plan.layout.bundle_dir,
            today=plan.today,
            declarations_dir=plan.layout.config_dir,
            dry_run=False,
        )
        for installer in plan.installers
    )
    if work_tracker_okf.init.install_bundle in plan.installers and all(install.ok for install in installs):
        seeded = seed_provenance(plan.layout)
        if seeded is not None:
            written.append(seeded)

    return WorkspaceInit(
        layout=plan.layout,
        created=plan.directories,
        notices=plan.notices,
        written=tuple(written),
        deleted=tuple(deleted),
        scaffold=scaffold,
        installs=installs,
    )


__all__ = [
    "GITIGNORE_FILENAME",
    "INSTALLERS",
    "InstallResult",
    "Installer",
    "PlannedWrite",
    "WorkspaceInit",
    "WorkspacePlan",
    "apply_init",
    "plan_init",
]
