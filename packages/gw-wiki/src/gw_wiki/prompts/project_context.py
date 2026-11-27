"""Project-context renderer for subagent system prompts.

Reads the workspace's style-and-log convention document and emits a compact
deterministic block covering the `## Style` rules and the `## Log format`
section.

Pure: no LLM calls, no network, no mutation. Returns the empty string when no
candidate file exists, so callers can pass the result through unchanged.

Three candidates are tried in order, and the first that exists is the only
one read:

1. `<config_dir>/conventions/style-and-log.md` -- where `gw bootstrap` now
   writes the `## Style` and `## Log format` sections. It is first because a
   bootstrapped root `AGENTS.md` no longer carries them at all.
2. `<root>/AGENTS.md` -- the fallback for a workspace not yet re-bootstrapped,
   whose root file still holds both sections.
3. `<root>/CLAUDE.md` -- last, because at the workspace root it is, by
   construction, the one-line `@AGENTS.md` pointer `workspace.init` writes.
   No `@` pointer is followed (D-002).

A file that exists but lacks a section simply omits that section; nothing
falls through to a later candidate per section.

Every location is beneath the workspace layout, never a catalogued repo's own
root files (work item `feature-unified-context-files-local-overlays`, D-001).
It takes the **layout**, not a directory, so that two consumers of one
renderer cannot look in two places -- which is exactly what `ingest` and
`lint` did, and one of the two read a directory nothing ever writes a context
file into.

The label in each heading is the file's path relative to the workspace root
in posix form (`.gw/conventions/style-and-log.md`, `AGENTS.md`), or its bare
name when it lies outside the root (a relocated `config_dir`).

The fence-aware section walker is kept verbatim -- it exists so a
`## [YYYY-MM-DD]` sample inside a fenced code block does not falsely terminate
the `## Log format` section, which is a named regression, not incidental care.
"""

from __future__ import annotations

from pathlib import Path

from gw_kernel.workspace.context_seed import CONVENTIONS_DIRNAME, STYLE_AND_LOG_CONVENTION
from gw_kernel.workspace.layout import WorkspaceLayout


def _candidates(layout: WorkspaceLayout) -> tuple[Path, ...]:
    """The files tried in order: the convention document, then the root pair."""
    return (
        layout.config_dir / CONVENTIONS_DIRNAME / STYLE_AND_LOG_CONVENTION,
        layout.root / "AGENTS.md",
        layout.root / "CLAUDE.md",
    )


def render_project_context(layout: WorkspaceLayout) -> str:
    """Render a compact project-context block for subagent system prompts.

    Reads the first existing file of `<config_dir>/conventions/style-and-log.md`,
    `<root>/AGENTS.md`, `<root>/CLAUDE.md`. Composes
    `## Project style (<label> §Style)` and `## Log format (<label> §Log format)`,
    each omitted when its section is absent. Returns `""` when no candidate
    exists, so a workspace that declares no project context simply contributes
    no block; never raises for a missing file.
    """
    for schema in _candidates(layout):
        if schema.exists():
            return _render(schema, _label(schema, layout.root))
    return ""


def _label(path: Path, root: Path) -> str:
    """*path* relative to *root* in posix form, or its name when outside it."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _render(schema_path: Path, label: str) -> str:
    """Compose the rendered block for one schema file, labelled *label*."""
    sections: list[str] = []

    style_body = _extract_section(schema_path, "Style")
    if style_body:
        sections.append(f"## Project style ({label} §Style)\n\n{style_body}")

    log_body = _extract_section(schema_path, "Log format")
    if log_body:
        sections.append(f"## Log format ({label} §Log format)\n\n{log_body}")

    return "\n\n".join(sections).rstrip()


def _extract_section(schema_path: Path, heading: str) -> str:
    """Return the body of the first `## <heading>` section in *schema_path*.

    Body starts after the matching `## <heading>` line and continues until the
    next document-level `## ` heading or end-of-file. Fenced code blocks
    (``` or ~~~) are tracked so headings inside them do not terminate the
    section. Leading and trailing blank lines are stripped.
    """
    text = schema_path.read_text(encoding="utf-8")
    target = f"## {heading}"
    body: list[str] = []
    in_section = False
    in_fence = False
    for line in text.splitlines():
        stripped = line.lstrip()
        if in_section:
            if not in_fence and (stripped.startswith("```") or stripped.startswith("~~~")):
                in_fence = True
            elif in_fence and (stripped.startswith("```") or stripped.startswith("~~~")):
                in_fence = False
            elif not in_fence and line.startswith("## "):
                break
            body.append(line)
        elif line.strip() == target:
            in_section = True
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    return "\n".join(body)


__all__ = ["render_project_context"]
