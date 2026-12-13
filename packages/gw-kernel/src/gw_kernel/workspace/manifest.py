"""`<root>/workspace.yaml` — the workspace's one configuration surface.

Four layout overrides, five role-override wildcards, the bundle declarations
(`repositories`, `ignore`, `state_gate`), a version, a provenance stamp, a
topic, and one `env-only` entry documenting the discovery override.
The plugin backends belong to `models-io`; the guidance block is deferred until
its consumer exists. The `workflow.*` keys are declared here but homed in the
workflow file `workflow_config` names, not in `workspace.yaml`.

`roles` is the one line C2 amends. The role *concept* does belong to
`subagents-io` and `models-io` — `resolve_role_spec` takes both mappings as
arguments by design — but the *key declaration* belongs to whoever owns the
file it lives in, and that is this package. Storing it here is what makes
`gw config set roles.librarian.model_id …` work through config-io's validated,
rollback-safe path instead of inventing a second config surface. Regrouping
the resolved keys into per-role dicts is `roles.py`'s; `Manifest` itself is
untouched, because roles are not layout.

`version: 1` is a **fresh format**, not v3 of `.graph-wiki.yaml`. A manifest at
any other version raises: there is no migration path, and converting the live
workspace belongs to a later work item.

The catalog is the whole reason this is `config-io` rather than hand-rolled
validators: `gw config get/set`, the env mapping and the JSON projection all
come for free, and roughly 250 lines of bespoke checking does not get written.
"""

from __future__ import annotations

import difflib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from config_io import (
    ConfigEntry,
    LayeredYamlStore,
    PlainYamlStore,
    Resolved,
    StoreValidationError,
    dotted,
    expand_wildcards,
    find_entry,
    resolve_all,
    resolve_key,
    set_key,
)

from gw_kernel.workspace.errors import WorkspaceError, WorkspaceNotFound
from gw_kernel.workspace.guidance_keys import ENABLED_KEY as GUIDANCE_ENABLED_KEY
from gw_kernel.workspace.guidance_keys import JUDGE_CONSENT
from gw_kernel.workspace.guidance_keys import JUDGE_KEY as GUIDANCE_JUDGE_KEY
from gw_kernel.workspace.layout import (
    DEFAULT_BUNDLE_DIR,
    DEFAULT_CONFIG_DIR,
    LOCAL_MANIFEST_FILENAME,
    MANIFEST_FILENAME,
    WorkspaceLayout,
)
from gw_kernel.workspace.workflow_file import (
    DEFAULT_WORKFLOW_FILE,
    WORKFLOW_CONFIG_KEY,
    check_legacy_workflow_keys,
    missing_workflow_file,
    validate_workflow_document,
    workflow_file_path,
)

#: The one format this package reads.
MANIFEST_VERSION = 1

#: The provider backends a role may name. Declared here because both the
#: catalog entry below and `roles.role_spec`'s refusal read it, and a second
#: literal is how the two would drift apart.
BACKENDS: tuple[str, ...] = ("bedrock", "vercel", "claude_code")

#: The discovery override. `discovery.resolve` reads the variable directly; the
#: catalog carries it as an `env-only` entry anyway, because the catalog is
#: where a key gets documented and a key the CLI cannot name is one users have
#: to be told about in prose.
WORKSPACE_DIR_ENV = "GRAPH_WORKS_DIR"

#: The origins that name a value some human typed into a file. Both bypass
#: config-io's set-time checks — a hand-edited overlay is no more validated
#: than a hand-edited base — so `checked` covers both. `"env"` stays
#: fail-open (config-io's documented rule) and `"default"` is catalog-authored.
STORED_ORIGINS: frozenset[str] = frozenset({"manifest", "local", "workflow", "workflow-local"})

#: config-io's two layer origins, renamed for a key read from the workflow file pair.
_WORKFLOW_ORIGINS: Mapping[str, str] = {"manifest": "workflow", "local": "workflow-local"}

CATALOG: tuple[ConfigEntry, ...] = (
    ConfigEntry(
        key="version",
        type="int",
        default=MANIFEST_VERSION,
        description="Manifest format version. There is no migration path; a foreign version is refused.",
        write_policy="read-only",
    ),
    ConfigEntry(
        key="initialized_at",
        type="str",
        default="",
        description="ISO date this workspace was initialized.",
        write_policy="provenance",
    ),
    ConfigEntry(
        key="topic",
        type="str",
        default=None,
        description="Display name for this workspace.",
    ),
    ConfigEntry(
        key="layout.bundle_dir",
        type="str",
        default=DEFAULT_BUNDLE_DIR,
        description="The OKF bundle directory, relative to the workspace root.",
    ),
    ConfigEntry(
        key="layout.config_dir",
        type="str",
        default=DEFAULT_CONFIG_DIR,
        description=(
            "The control plane — declarations (`schema/`, `sections/`, `tags.yaml`) "
            "and the `.gitignore` anchor — relative to the root."
        ),
    ),
    ConfigEntry(
        key="layout.cache_dir",
        type="str",
        default=None,
        description=(
            "Gitignored machine state — the graph database — relative to the root. "
            "Absent derives from `layout.config_dir`."
        ),
    ),
    ConfigEntry(
        key="layout.worktrees_dir",
        type="str",
        default=None,
        description=("Gitignored feature worktrees, relative to the root. Absent derives from `layout.config_dir`."),
    ),
    # The bundle declarations. `repositories.*.path` mirrors the
    # `roles.*.<field>` wildcard shape: one entry per repo, keyed on name.
    ConfigEntry(
        key="repositories.*.path",
        type="str",
        default=None,
        description="Checkout path for one repository this workspace scans, relative to the workspace root.",
    ),
    ConfigEntry(
        key="repositories.*.checkout",
        type="str",
        default=None,
        description=(
            "The working checkout of a repository whose path is an in-bundle clone "
            "(okf/repositories/<name>/references/git). Every gw verb except scan works there. "
            "Relative to the workspace root; usually overridden per machine in workspace.local.yaml."
        ),
    ),
    ConfigEntry(
        key="repositories.*.ignore",
        type="list[str]",
        default=None,
        description="Per-repository git glob pathspecs to exclude, merged with the global `ignore:` list.",
    ),
    ConfigEntry(
        key="repositories.*.finish.strategy",
        type="str",
        default=None,
        description=(
            "How `gw work integrate` merges this repository's finish source when no --strategy is "
            "given: squash, merge (--no-ff) or ff. Absent means squash."
        ),
        allowed=("squash", "merge", "ff"),
    ),
    # The repository gate (feature-gate-receipts). `gw work gate` runs `full`
    # as the stage-boundary gate; `scoped` is a fix-wave recheck template.
    # Validation beyond type lives in `workspace.gate_config`.
    ConfigEntry(
        key="repositories.*.gate.full",
        type="str",
        default=None,
        description="The full gate command `gw work gate run` executes in the item's worktree via `sh -c`.",
    ),
    ConfigEntry(
        key="repositories.*.gate.scoped.roots",
        type="str",
        default=None,
        description="One repository-relative glob naming package roots a scoped gate runs per (e.g. `packages/*`).",
    ),
    ConfigEntry(
        key="repositories.*.gate.scoped.command",
        type="str",
        default=None,
        description="Scoped gate command template; must contain `{name}` (a matched root's basename), no other field.",
    ),
    ConfigEntry(
        key="repositories.*.gate.units",
        type="str",
        default=None,
        description=(
            "Command printing this repository's gate-unit manifest as JSON (run in the gated worktree). "
            "Absent means the whole tree is one unit running `gate.full`."
        ),
    ),
    ConfigEntry(
        key="repositories.*.gate.extra_inputs",
        type="list[str]",
        default=None,
        description="Repository-relative globs folded into every gate unit's input hash.",
    ),
    ConfigEntry(
        key="repositories.*.worktree.setup",
        type="list[str]",
        default=None,
        description=(
            "Shell commands `gw work place` runs in order (`sh -c`) in a freshly placed worktree, after the "
            "built-in submodule step when the repository has a `.gitmodules`: `git submodule update --init "
            "--reference <common-dir>/modules/<name> -- <path>` for each submodule the main checkout already "
            "holds, reusing its objects, then `git submodule update --init --recursive`. "
            "The first non-zero exit refuses the placement as `setup-failed`; commands must be idempotent."
        ),
    ),
    ConfigEntry(
        key="ignore",
        type="list[str]",
        default=[],
        description="Global git glob pathspecs excluded from every repository's scan.",
    ),
    ConfigEntry(
        key="state_gate.enabled",
        type="bool",
        default=True,
        description="Whether the state gate blocks a scan on an unclean branch.",
    ),
    ConfigEntry(
        key="state_gate.branches",
        type="list[str]",
        default=["main"],
        description="Branches the state gate treats as clean-required. Empty list is valid and intentional.",
    ),
    ConfigEntry(
        key="read_index.enabled",
        type="bool",
        default=True,
        description="Whether display reads use the persisted read index; false forces the full bundle load "
        "(a cache switch, settable per machine with --local).",
    ),
    # The workspace role override. Five wildcard entries rather than one per
    # role per field: `config_io.expand_wildcards` handles the
    # `roles.*.<field>` shape natively, so the catalog stays the size of the
    # field list and a new role costs nothing here.
    #
    # Every default is `None` on purpose. `expand_wildcards` yields only keys
    # actually present in the file, and a `None` default keeps an absent field
    # absent rather than materializing a value that would shadow the packaged
    # one. Partial override is the whole point of the layering.
    ConfigEntry(
        key="roles.*.model_id",
        type="str",
        default=None,
        description="Model id for one role, overriding the packaged catalog.",
    ),
    ConfigEntry(
        key="roles.*.backend",
        type="str",
        default=None,
        description="Provider backend for one role.",
        allowed=BACKENDS,
    ),
    ConfigEntry(
        key="roles.*.region",
        type="str",
        default=None,
        description="Provider region for one role. Absent means the provider's own default.",
    ),
    ConfigEntry(
        key="roles.*.max_tokens",
        type="int",
        default=None,
        description="Output token cap for one role.",
    ),
    ConfigEntry(
        key="roles.*.max_concurrency",
        type="int",
        default=None,
        description="Fan-out width for one role, read by the subagent pool's semaphore.",
    ),
    ConfigEntry(
        key=WORKFLOW_CONFIG_KEY,
        type="str",
        default=None,
        description=(
            "The workflow file (its workflow: and pipeline: sections), resolved relative to the workspace root. "
            "Its machine-local overlay is the <stem>.local<suffix> sibling."
        ),
    ),
    # Homed in the workflow file workflow_config names, not in workspace.yaml (D-004):
    # same keys, routed by resolve_checked_key.
    ConfigEntry(
        key="workflow.auto_drive.max_parallel",
        type="int",
        default=2,
        description="How many autonomous or relay workers auto-drive may have in flight at once.",
    ),
    ConfigEntry(
        key="workflow.auto_drive.max_attend",
        type="int",
        default=1,
        description=(
            "How many human-attended (mode: attend) workers auto-drive may have in flight "
            "at once, counted separately from max_parallel."
        ),
    ),
    ConfigEntry(
        key="workflow.auto_drive.supervise_merges",
        type="bool",
        default=False,
        description=(
            "Mirror every finish-stage merge question to the human. "
            "Off by default: auto-drive answers `merge` itself for a non-root "
            "child whose merge target is its owner's own integration branch "
            "(never the release base, never a root's own finish)."
        ),
    ),
    ConfigEntry(
        key="workflow.gate.unit_jobs",
        type="int",
        default=None,
        description="Per-machine cap on how many gate units one run executes at once (min with the manifest's jobs).",
    ),
    ConfigEntry(
        key="workflow.gate.max_concurrent",
        type="int",
        default=None,
        description=(
            "How many `gw work gate` runs may execute at once on this machine; unset is unlimited. "
            "Set per machine in the workflow file's .local sibling."
        ),
    ),
    ConfigEntry(
        key="workflow.workspace_commits",
        type="str",
        default="auto",
        description=(
            "Whether gw verbs commit their own workspace writes: `auto` (only when the workspace is "
            "its own git repository), `on` (in any enclosing repository, on its checked-out branch) "
            "or `off`."
        ),
    ),
    ConfigEntry(
        key=GUIDANCE_ENABLED_KEY,
        type="bool",
        default=False,
        description=(
            "Whether `gw work next` computes a guidance packet and writes `references/guidance-<phase>.md`. "
            "When false (the default), the JSON carries empty guidance and one "
            "`guidance off (workflow.guidance.enabled)` warning, and `--file` is ignored."
        ),
    ),
    ConfigEntry(
        key=GUIDANCE_JUDGE_KEY,
        type="bool",
        default=False,
        description=(
            "Whether plan and execute ask the hosted judge (default false); setting it to true is the "
            "consent to this: " + JUDGE_CONSENT
        ),
    ),
    ConfigEntry(
        key="toolchain.git",
        type="str",
        default=None,
        description=(
            "The git executable gw uses for gate-feeding probes: an absolute path or a name on PATH. "
            "Wins over GW_GIT, which wins over `git` on PATH. Usually set per machine in workspace.local.yaml."
        ),
    ),
    ConfigEntry(
        key="workspace.dir",
        type="str",
        default=None,
        description=f"Workspace directory override. Set {WORKSPACE_DIR_ENV} in the environment.",
        kind="env-only",
        env_var=WORKSPACE_DIR_ENV,
    ),
)


def is_workflow_key(key: str) -> bool:
    """Whether *key* is homed in the workflow file rather than `workspace.yaml` (D-004)."""
    return key.startswith("workflow.")


#: Every concrete key the workflow file's `workflow:` block may hold.
WORKFLOW_KEYS: frozenset[str] = frozenset(entry.key for entry in CATALOG if is_workflow_key(entry.key))


@dataclass(frozen=True, slots=True)
class Manifest:
    """One `workspace.yaml`, resolved. Every field is a value, never a path:
    turning the four overrides into resolved paths is `layout_for`'s job.

    `cache_dir` and `worktrees_dir` are `None` when the manifest does not
    override them — `layout_for` reads `None` as "derive from `config_dir`",
    the same absent-means-derive contract the catalog entries above declare.
    """

    version: int
    initialized_at: str
    topic: str | None
    bundle_dir: str
    config_dir: str
    cache_dir: str | None
    worktrees_dir: str | None


def defaults() -> Manifest:
    """What a workspace with no overrides behaves as."""
    return Manifest(
        version=MANIFEST_VERSION,
        initialized_at="",
        topic=None,
        bundle_dir=DEFAULT_BUNDLE_DIR,
        config_dir=DEFAULT_CONFIG_DIR,
        cache_dir=None,
        worktrees_dir=None,
    )


def _text(values: Mapping[str, object], key: str, fallback: str) -> str:
    value = values.get(key)
    return value if isinstance(value, str) and value.strip() else fallback


def _optional_text(values: Mapping[str, object], key: str) -> str | None:
    value = values.get(key)
    return value if isinstance(value, str) and value.strip() else None


def _version(value: object, path: Path) -> int:
    # `bool` is an `int`: a manifest carrying `version: true` is a broken
    # manifest, not version 1.
    if isinstance(value, bool) or not isinstance(value, int):
        raise WorkspaceError(f"{path}: `version` must be an integer, got {value!r}")
    if value != MANIFEST_VERSION:
        raise WorkspaceError(
            f"{path}: manifest version {value} is not supported — this package reads version "
            f"{MANIFEST_VERSION} only, and there is no migration path."
        )
    return value


def check_version(values: Mapping[str, object], path: Path) -> int:
    """Refuse a manifest this package does not read.

    Shared by `read` and by `roles.workspace_roles`, so the two can never
    disagree about what a readable manifest is. An absent `version` is
    `MANIFEST_VERSION`: that is what lets a caller hand this a raw
    `read_explicit()` mapping — `{}` for an absent or empty file — without an
    `exists()` branch of its own.
    """
    return _version(values.get("version", MANIFEST_VERSION), path)


def manifest_store(path: str | Path) -> LayeredYamlStore:
    """The store every workspace-config reader goes through.

    A two-layer view: the committed `workspace.yaml` under the gitignored,
    per-machine `workspace.local.yaml` beside it. Overlay wins, mappings
    deep-merge, everything else replaces wholesale. The store is read-only —
    a write names its layer (`store.base` / `store.overlay`) and goes through
    `config_io.set_key` on that plain store.

    A **read** seam (D-004) that also hands back the write-side layers.
    `set_value` below is the one other site that names `PlainYamlStore`
    itself; `gw_cli.config_cli.main._store` writes by reading
    `.base` / `.overlay` off the `LayeredYamlStore` this function already
    built, rather than constructing its own. `config_io.set_key` is
    read-mutate-write and this layered store is deliberately read-only, which
    is why a write must name a layer at all.
    `tests/guards/gw-kernel/test_workspace_store_boundary.py` is what makes that a rule rather
    than a convention; the type system cannot express it, since every
    `config-io` entry point takes `ConfigStore` and `ConfigStore` declares
    `write`.

    Takes a path rather than only a layout because `discovery.resolve` calls
    `read(root / MANIFEST_FILENAME)` before any layout exists.
    """
    manifest_path = Path(path)
    return LayeredYamlStore(
        base=PlainYamlStore(manifest_path),
        overlay=PlainYamlStore(manifest_path.parent / LOCAL_MANIFEST_FILENAME),
    )


def workspace_store(layout: WorkspaceLayout) -> LayeredYamlStore:
    """`manifest_store` for a resolved workspace."""
    return manifest_store(layout.manifest_path)


def dispatch_store(path: str | Path) -> LayeredYamlStore:
    """A dispatch document and its sibling machine-local overlay."""
    shared_path = Path(path)
    local_path = shared_path.with_name(f"{shared_path.stem}.local{shared_path.suffix}")
    return LayeredYamlStore(base=PlainYamlStore(shared_path), overlay=PlainYamlStore(local_path))


def _unknown_manifest_leaves(layer: Mapping[str, object]) -> list[str]:
    """Dotted leaves of *layer* that match no stored catalog entry, in document order.

    Walks the mapping against the catalog's key segments, so a `*` segment
    matches exactly one mapping key whatever characters it holds. `workflow.*`
    leaves are left to `check_legacy_workflow_keys`, which owns their message,
    and an `env-only` entry is never read from a file, so it counts as unknown.
    """
    patterns = [entry.key.split(".") for entry in CATALOG if entry.kind != "env-only"]
    unknown: list[str] = []

    def walk(node: Mapping[str, object], depth: int, live: list[list[str]], prefix: str) -> None:
        for raw_key, child in node.items():
            key = str(raw_key)
            dotted_key = f"{prefix}.{key}" if prefix else key
            if depth == 0 and key == "workflow":
                continue
            matching = [p for p in live if len(p) > depth and p[depth] in ("*", key)]
            if not matching:
                unknown.extend(_leaf_paths(child, dotted_key))
            elif isinstance(child, Mapping) and not any(len(p) == depth + 1 for p in matching):
                walk(child, depth + 1, matching, dotted_key)
            # Otherwise the key is known and only its value's shape is in question
            # (a leaf holding a mapping, a block left null): `checked`'s concern, not the key guard's.

    walk(layer, 0, patterns, "")
    return unknown


def _leaf_paths(value: object, prefix: str) -> list[str]:
    if isinstance(value, Mapping) and value:
        return [leaf for key, child in value.items() for leaf in _leaf_paths(child, f"{prefix}.{key}")]
    return [prefix]


def check_unknown_manifest_keys(
    *,
    manifest_path: Path,
    base: Mapping[str, object],
    local_manifest_path: Path,
    overlay: Mapping[str, object],
) -> None:
    """Refuse a manifest layer carrying a key outside the config catalog.

    A hand-edited manifest bypasses config-io's set-time key check, so a
    misspelled key would otherwise be accepted and its setting silently never
    applied. Reject rather than warn, as the workflow file does.
    """
    for path, layer in ((manifest_path, base), (local_manifest_path, overlay)):
        unknown = _unknown_manifest_leaves(layer)
        if not unknown:
            continue
        key = unknown[0]
        near = difflib.get_close_matches(key, [e.key for e in CATALOG if e.kind != "env-only"], n=3, cutoff=0.4)
        hint = f"; did you mean: {', '.join(near)}" if near else ""
        raise WorkspaceError(f"{path}: unknown key {key}{hint}")


def read(path: str | Path, *, environ: Mapping[str, str] | None = None) -> Manifest:
    """Read and resolve *path*.

    Raises `WorkspaceNotFound` when the file is absent — that is the sentence a
    caller who has not initialized a workspace needs — and `WorkspaceError` for
    a manifest that is not YAML, not a mapping at the top level, or at a
    version this package does not read.

    *environ* exists so the `env-only` entry resolves without reading the
    process environment on this package's own initiative, matching
    `config_io.resolve_all`'s required keyword. Nothing on `Manifest` comes
    from it: the one env-mapped key is the workspace directory, which
    `discovery` has already used by the time this is called.
    """
    path = Path(path)
    if not path.exists():
        raise WorkspaceNotFound(
            f"{path}: no {MANIFEST_FILENAME} here, so this is not a graph-works workspace. "
            "Initialize one with `gw_kernel.plan_init` / `apply_init`."
        )
    try:
        store = manifest_store(path)
        resolved = resolve_all(CATALOG, store=store, environ={} if environ is None else environ)
        check_legacy_workflow_keys(
            manifest_path=path,
            base=store.read_base_explicit(),
            local_manifest_path=store.overlay.path,
            overlay=store.read_overlay_explicit(),
        )
        check_unknown_manifest_keys(
            manifest_path=path,
            base=store.read_base_explicit(),
            local_manifest_path=store.overlay.path,
            overlay=store.read_overlay_explicit(),
        )
    except StoreValidationError as exc:
        raise WorkspaceError(f"{path}: {exc}") from exc
    values: dict[str, object] = {item.key: item.value for item in resolved}
    topic = values.get("topic")
    return Manifest(
        version=check_version(values, path),
        initialized_at=_text(values, "initialized_at", ""),
        topic=topic if isinstance(topic, str) and topic.strip() else None,
        bundle_dir=_text(values, "layout.bundle_dir", DEFAULT_BUNDLE_DIR),
        config_dir=_text(values, "layout.config_dir", DEFAULT_CONFIG_DIR),
        cache_dir=_optional_text(values, "layout.cache_dir"),
        worktrees_dir=_optional_text(values, "layout.worktrees_dir"),
    )


def checked(resolved: Resolved, *, source: Path) -> object:
    """A manifest-stored value that matches its own catalog entry, or a refusal.

    A hand-edited manifest bypasses config-io's set-time checks,
    so a reader that trusts a stored value trusts a file nothing validated.

    **Only a stored origin is checked** — `STORED_ORIGINS`, which is
    `"manifest"` (the committed file) and `"local"` (the per-machine
    overlay). Both are hand-editable and neither passed through config-io's
    set-time checks. An env value stays fail-open — that is config-io's
    documented rule and this is not the place to relitigate it — and a
    default is catalog-authored, so trusted by construction.

    Raises:
        WorkspaceError: for a stored value whose shape contradicts the
            catalog's declared `type` or `allowed`.
    """
    if resolved.origin not in STORED_ORIGINS:
        return resolved.value
    value = resolved.value
    entry = resolved.entry
    where = f"{source}: {resolved.key}"
    if entry.type == "int":
        # `bool` is an `int`: `max_parallel: true` is a broken manifest, not 1.
        # Without this carve-out the check passes the value it exists to catch.
        if isinstance(value, bool) or not isinstance(value, int):
            raise WorkspaceError(f"{where}: expects an integer, got {value!r}")
    elif entry.type == "bool":
        if not isinstance(value, bool):
            raise WorkspaceError(f"{where}: expects a boolean, got {value!r}")
    elif entry.type == "list[str]":
        if not isinstance(value, list) or not all(isinstance(member, str) for member in value):
            raise WorkspaceError(f"{where}: expects a list of strings, got {value!r}")
    else:
        if not isinstance(value, str):
            raise WorkspaceError(f"{where}: expects a string, got {value!r}")
        if entry.allowed and value not in entry.allowed:
            raise WorkspaceError(f"{where}: must be one of {sorted(entry.allowed)}, got {value!r}")
    return value


def _check_resolved(
    resolved: Resolved, *, explicit: Mapping[str, object], base_path: Path, local_path: Path
) -> Resolved:
    """Refuse a malformed stored value while preserving its resolution metadata."""
    # `resolve_key` treats a stored null as unset and returns the catalog
    # default, so the raw mapping is the only place a deliberate null remains
    # visible. Optional keys whose default is already None retain their normal
    # unset meaning; a null that hides a real default is the ambiguous case.
    #
    # A stored explicit null always resolves with origin "default" (see
    # `resolve_key`), so which layer actually holds the null cannot be
    # recovered from the already-merged `explicit` mapping alone — this
    # refusal names the base layer regardless of which file the null is
    # actually in.
    if (
        resolved.entry.default is not None
        and dotted.has(explicit, resolved.key)
        and dotted.get(explicit, resolved.key) is None
    ):
        raise WorkspaceError(
            f"{base_path}: {resolved.key}: is explicitly null. This key has a real default, so a "
            "null here inherits it while reading as a deliberate setting — remove the line, or set a value."
        )
    # Unlike the null check above, a *malformed* (wrong-type) value's origin
    # is exactly which layer produced it — "local" / "workflow-local" only when
    # the overlay itself carries the winning value (see `resolve_key`) — so the
    # refusal can and does name the actual offending file.
    source = local_path if resolved.origin in ("local", "workflow-local") else base_path
    checked(resolved, source=source)
    return resolved


def _manifest_layers(layout: WorkspaceLayout) -> tuple[LayeredYamlStore, dict[str, object], dict[str, object]]:
    """Both manifest layers, read once and refused when they still carry a moved `workflow.*` key."""
    store = workspace_store(layout)
    try:
        base, overlay = store.read_base_explicit(), store.read_overlay_explicit()
    except StoreValidationError as exc:
        raise WorkspaceError(str(exc)) from exc
    check_legacy_workflow_keys(
        manifest_path=layout.manifest_path,
        base=base,
        local_manifest_path=layout.local_manifest_path,
        overlay=overlay,
    )
    check_unknown_manifest_keys(
        manifest_path=layout.manifest_path,
        base=base,
        local_manifest_path=layout.local_manifest_path,
        overlay=overlay,
    )
    return store, base, overlay


def workflow_store(layout: WorkspaceLayout) -> LayeredYamlStore:
    """The workflow file pair `workflow_config` names, its top level and `workflow:` block validated.

    `pipeline:` is neither parsed nor checked here, so a broken dispatch rule
    fails dispatch, not every reader of `workflow.workspace_commits`.
    """
    _, base, overlay = _manifest_layers(layout)
    shared = workflow_file_path(manifest_path=layout.manifest_path, base=base, overlay=overlay)
    if not shared.is_file():
        raise missing_workflow_file(shared)
    store = dispatch_store(shared)
    for layer in (store.base, store.overlay):
        try:
            document = layer.read_explicit()
        except StoreValidationError as exc:
            raise WorkspaceError(str(exc)) from exc
        validate_workflow_document(layer.path, document, keys=WORKFLOW_KEYS)
    return store


def _workflow_read_store(layout: WorkspaceLayout) -> LayeredYamlStore:
    """`workflow_store`, except a pre-manifest workspace (no `workspace.yaml`) reads against an empty pair.

    The placeholder names files beneath a directory that does not exist, so no stray
    `workflow.yaml` in the root is read and every `workflow.*` read resolves to its catalog
    default; a manifest that exists without `workflow_config` still refuses (D-006).
    """
    if os.path.lexists(layout.manifest_path):
        return workflow_store(layout)
    return dispatch_store(layout.root / ".gw-no-workflow-config" / "workflow.yaml")


def _resolve_workflow(store: LayeredYamlStore, key: str, *, environ: Mapping[str, str]) -> Resolved:
    resolved = resolve_key(CATALOG, key, store=store, environ=environ)
    resolved = replace(resolved, origin=_WORKFLOW_ORIGINS.get(resolved.origin, resolved.origin))
    return _check_resolved(
        resolved, explicit=store.read_explicit(), base_path=store.base.path, local_path=store.overlay.path
    )


def resolve_checked_key(layout: WorkspaceLayout, key: str, *, environ: Mapping[str, str]) -> Resolved:
    """Resolve one key from its home and reject malformed hand-edited values.

    A `workflow.*` catalog key resolves from the workflow file pair; every
    other key, and an unknown key (so config-io names it), from the manifest.
    """
    store, _, _ = _manifest_layers(layout)
    if is_workflow_key(key) and find_entry(CATALOG, key) is not None:
        return _resolve_workflow(_workflow_read_store(layout), key, environ=environ)
    resolved = resolve_key(CATALOG, key, store=store, environ=environ)
    return _check_resolved(
        resolved,
        explicit=store.read_explicit(),
        base_path=layout.manifest_path,
        local_path=layout.local_manifest_path,
    )


def resolve_checked_all(layout: WorkspaceLayout, *, environ: Mapping[str, str]) -> list[Resolved]:
    """Every catalog key from its home, in `resolve_all`'s order, malformed values refused."""
    store, _, _ = _manifest_layers(layout)
    explicit = store.read_explicit()
    workflow = _workflow_read_store(layout)
    keys = [entry.key for entry in CATALOG if "*" not in entry.key] + expand_wildcards(CATALOG, store=store)
    return [
        _resolve_workflow(workflow, key, environ=environ)
        if is_workflow_key(key)
        else _check_resolved(
            resolve_key(CATALOG, key, store=store, environ=environ),
            explicit=explicit,
            base_path=layout.manifest_path,
            local_path=layout.local_manifest_path,
        )
        for key in keys
    ]


def value_source(layout: WorkspaceLayout, resolved: Resolved) -> Path:
    """The file a resolved value came from, for a refusal that names it."""
    if is_workflow_key(resolved.key):
        store = _workflow_read_store(layout)
        return store.overlay.path if resolved.origin == "workflow-local" else store.base.path
    return layout.local_manifest_path if resolved.origin == "local" else layout.manifest_path


def _checked_value(layout: WorkspaceLayout, key: str) -> object:
    """One concrete key's checked value for typed core consumers."""
    return resolve_checked_key(layout, key, environ={}).value


def checked_int(layout: WorkspaceLayout, key: str) -> int:
    """*key* from this workspace's manifest as an `int`, or a refusal."""
    value = _checked_value(layout, key)
    if not isinstance(value, int):  # pragma: no cover -- `checked` refuses every non-int stored value,
        # and a catalog default is authored at the declared type; duplicating the type test here would
        # put the catalog's declared type in two places
        raise WorkspaceError(f"{layout.manifest_path}: {key}: expects an integer, got {value!r}")
    return value


def checked_str(layout: WorkspaceLayout, key: str) -> str:
    """*key* from this workspace's manifest as a `str`, or a refusal."""
    value = _checked_value(layout, key)
    if not isinstance(value, str):  # pragma: no cover -- see `checked_int`
        raise WorkspaceError(f"{layout.manifest_path}: {key}: expects a string, got {value!r}")
    return value


def checked_bool(layout: WorkspaceLayout, key: str) -> bool:
    """*key* from this workspace's manifest as a `bool`, or a refusal.

    `bool` is tested before anything int-shaped -- `isinstance(True, int)` is
    true, so `checked()` carves bools out of the `int` branch (see line ~392)
    before either helper's own guard runs; that's why both `checked_int` and
    `checked_bool`'s own `isinstance` raises are unreachable and marked
    `# pragma: no cover`.
    """
    value = _checked_value(layout, key)
    if not isinstance(value, bool):  # pragma: no cover -- see `checked_int`
        raise WorkspaceError(f"{layout.manifest_path}: {key}: expects a boolean, got {value!r}")
    return value


def set_value(path: str | Path, key: str, raw_value: str) -> Resolved:
    """Write one key through `config_io`'s validated, rollback-safe path.

    Thin on purpose. The catalog is the only thing this package adds, and
    binding it here is what keeps every caller from having to import it —
    refusals, coercion and the persistence check are all `config-io`'s.
    """
    if is_workflow_key(key):
        raise WorkspaceError(
            f"{key}: lives in the workflow file workflow_config names, not {Path(path).name}; use `gw config set`"
        )
    return set_key(CATALOG, key, raw_value, store=PlainYamlStore(Path(path)))


def render_initial(
    *,
    today: date,
    topic: str | None = None,
    repositories: Mapping[str, str] | None = None,
    ignore: Sequence[str] = (),
) -> str:
    """The manifest a fresh workspace is born with.

    Rendered by hand rather than dumped: the scalars and blocks here are not
    worth a YAML serializer this package does not otherwise declare, and
    `json.dumps` is the minimal correct YAML double-quoted scalar — the same
    call `code_wiki_okf.seed_files` makes, for the same reason.

    The four layout keys are deliberately absent: an unset override *is* the
    default, and writing them out would freeze today's defaults into every new
    workspace. `repositories`/`ignore` are the opposite case: they carry the
    bootstrap-time content itself (the repo this workspace was created for,
    the scanner excludes derived from the layout), not an override of a
    default, so they are always rendered — an empty `repositories: {}` when
    there is no repo root, same as `_repositories_text` used to write.

    The workflow file is referenced explicitly through workflow_config; init owns its seed.
    """
    lines = [f"version: {MANIFEST_VERSION}", f"initialized_at: {json.dumps(today.isoformat())}"]
    if topic is not None and topic.strip():
        lines.append(f"topic: {json.dumps(topic)}")
    lines.append(f"{WORKFLOW_CONFIG_KEY}: {DEFAULT_WORKFLOW_FILE}")
    if repositories:
        lines.append("repositories:")
        for name, path in repositories.items():
            lines.append(f"  {json.dumps(name)}:")
            lines.append(f"    path: {json.dumps(path)}")
    else:
        lines.append("repositories: {}")
    if ignore:
        lines.append("ignore:")
        lines.extend(f"  - {json.dumps(pattern)}" for pattern in ignore)
    else:
        lines.append("ignore: []")
    return "\n".join(lines) + "\n"


__all__ = [
    "BACKENDS",
    "CATALOG",
    "MANIFEST_VERSION",
    "STORED_ORIGINS",
    "WORKFLOW_KEYS",
    "WORKSPACE_DIR_ENV",
    "Manifest",
    "check_version",
    "checked",
    "checked_bool",
    "checked_int",
    "checked_str",
    "defaults",
    "dispatch_store",
    "is_workflow_key",
    "read",
    "render_initial",
    "resolve_checked_all",
    "resolve_checked_key",
    "set_value",
    "value_source",
    "workflow_store",
]
