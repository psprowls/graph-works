"""`context_seed`'s two-region renderer: the owner's head above the last
`## Workspace Conventions` line is carried byte for byte; the gw section from
that line to end-of-file is regenerated whole. Four rows: absent, owned,
legacy (`## Local Conventions`), foreign."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest
from gw_kernel.workspace.context_seed import (
    CLAUDE_POINTER,
    LEGACY_LOCAL_CONVENTIONS_HEADING,
    STYLE_AND_LOG_CONVENTION,
    WORKSPACE_CONVENTIONS_HEADING,
    ContextValues,
    classify_context_file,
    render_context_file,
    render_convention,
    render_workspace_section,
    shipped_conventions,
)

_CLAUDE_TEMPLATE_PATH = (
    Path(__file__).resolve().parents[2] / "src" / "gw_kernel" / "workspace" / "assets" / "CLAUDE.md.template"
)

VALUES = ContextValues(
    topic="Demo",
    initialized_at="2026-08-20",
    bundle_dir="okf",
    config_dir=".gw",
    workflow_file="workflow.yaml",
    workflow_local_file="workflow.local.yaml",
)

# The first real render of the section measured 4,654 bytes; ~10% headroom.
SECTION_BUDGET_BYTES = 5_120


def _values(**overrides) -> ContextValues:
    return replace(VALUES, **overrides)


def _render(existing: str | None = None, **overrides) -> str:
    return render_context_file(existing, _values(**overrides))


# The section's fixed ownership sentence (its third line): what makes a
# `## Workspace Conventions` line the real boundary rather than a quote.
OWNERSHIP = render_workspace_section(VALUES).splitlines()[2]
BOUNDARY = WORKSPACE_CONVENTIONS_HEADING + "\n\n" + OWNERSHIP + "\n"


def _boundary_lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.rstrip() == WORKSPACE_CONVENTIONS_HEADING)


def _everything(**overrides) -> str:
    """The gw section plus every convention document, joined: the full text
    gw ships for one set of values."""
    values = _values(**overrides)
    return "\n".join(
        [render_workspace_section(values), *(render_convention(name, values) for name in shipped_conventions())]
    )


# --- the four rows ------------------------------------------------------------


def test_absent_renders_stub_then_section():
    text = _render()
    assert text.startswith("# ") and "Demo" in text.split(WORKSPACE_CONVENTIONS_HEADING)[0]
    assert _boundary_lines(text) == 1 and text.endswith("\n")


def test_owned_head_is_carried_byte_for_byte_including_crlf():
    head = "# Mine\r\n\r\nNotes, no blank before EOF\r\n"
    assert _render(head + render_workspace_section(VALUES)).startswith(head)
    assert _render(head + BOUNDARY + "stale\n") == head + render_workspace_section(VALUES)


def test_the_last_boundary_line_wins():
    head = "# Mine\n\n```\n## Workspace Conventions\n```\n\n"
    out = _render(head + BOUNDARY + "old\n")
    assert out.startswith(head) and out.endswith(render_workspace_section(VALUES))


def test_a_decoy_h3_is_not_the_boundary():
    assert classify_context_file("### Workspace Conventions\n") == "foreign"


def test_the_four_shapes_are_classified():
    assert classify_context_file(None) == "absent"
    assert classify_context_file("x\n## Workspace Conventions  \n\n" + OWNERSHIP + "\n") == "owned"
    assert classify_context_file("x\n## Local Conventions\r\n") == "legacy"
    assert classify_context_file("x\n") == "foreign"


def test_a_fenced_boundary_without_the_ownership_sentence_is_not_the_boundary():
    probe = "# Mine\n\n```\n## Workspace Conventions\n```\n\nImportant owner text\n"
    assert classify_context_file(probe) == "foreign"
    out = _render(probe)
    assert out.startswith(probe) and out.endswith(render_workspace_section(VALUES))
    assert _render(out) == out


def test_a_bare_boundary_with_no_ownership_sentence_keeps_what_follows():
    out = _render("# Mine\n\n## Workspace Conventions\nMy own text\n")
    assert "My own text" in out.split(OWNERSHIP)[0]


def test_the_last_verified_boundary_wins_over_a_later_unverified_one():
    head = "# Mine\n\n"
    out = _render(head + BOUNDARY + "old\n\n```\n## Workspace Conventions\n```\n")
    assert out == head + render_workspace_section(VALUES)


def test_the_ownership_sentence_does_not_vary_with_the_values():
    other = render_workspace_section(_values(topic=None, config_dir="control", bundle_dir="kb"))
    assert other.splitlines()[2] == OWNERSHIP


def _legacy_render_with_owner_text_and_no_sentence() -> str:
    migrated = _render("# Graph-Works Workspace\nold\n\n## Local Conventions\n\nTeam note.\n")
    title, rest = migrated.split("\n", 1)
    edited = title + "\n\nOWNER DESCRIPTION\n" + rest
    return edited.replace(OWNERSHIP + "\n", "")


def test_a_bare_heading_beside_a_legacy_tail_is_foreign_and_keeps_owner_text():
    probe = _legacy_render_with_owner_text_and_no_sentence()
    assert classify_context_file(probe) == "foreign"
    out = _render(probe)
    assert out.startswith(probe) and "OWNER DESCRIPTION" in out
    assert _render(out) == out


def test_legacy_tail_moves_above_the_section():
    old = "# Graph-Works Workspace\nold gw body\n\n## Local Conventions\r\n\r\nTeam note.\r\n"
    out = _render(old)
    assert "old gw body" not in out
    assert "## Local Conventions\r\n\r\nTeam note.\r\n" in out.split(WORKSPACE_CONVENTIONS_HEADING)[0]


def test_a_legacy_heading_on_the_first_line_keeps_its_tail():
    out = _render("## Local Conventions\nOnly mine.\n")
    assert out.startswith("# ")
    assert "## Local Conventions\nOnly mine.\n\n" + WORKSPACE_CONVENTIONS_HEADING in out


def test_an_empty_legacy_tail_is_dropped():
    assert "## Local Conventions" not in _render("# x\n\n## Local Conventions\n  \n")


def test_a_foreign_file_is_kept_whole_above_the_section():
    assert _render("hand written, no newline").startswith("hand written, no newline\n\n")


def test_a_crlf_foreign_head_gains_a_crlf_separator_once():
    out = _render("# Mine\r\nline\r\n")
    assert out.startswith("# Mine\r\nline\r\n\r\n" + WORKSPACE_CONVENTIONS_HEADING)


@pytest.mark.parametrize(
    "existing",
    [
        None,
        "x",
        "# x\n\n## Local Conventions\nkeep\n",
        "h\n\n## Workspace Conventions\n",
        "h\n\n" + BOUNDARY,
        "# Mine\n\n```\n## Workspace Conventions\n```\n\nImportant owner text\n",
    ],
)
def test_rendering_is_idempotent(existing):
    once = _render(existing)
    assert _render(once) == once


# --- the gw section -----------------------------------------------------------


def test_the_section_template_has_the_boundary_once_and_no_marker_or_path():
    s = render_workspace_section(VALUES)
    assert [line for line in s.splitlines() if line.rstrip() == WORKSPACE_CONVENTIONS_HEADING] == [
        WORKSPACE_CONVENTIONS_HEADING
    ]
    assert s.startswith(WORKSPACE_CONVENTIONS_HEADING + "\n") and s.endswith("\n") and not s.endswith("\n\n")
    assert "{{" not in s and "<!--" not in s and "/Users/" not in s
    assert not re.search(r"^@", s, re.M)  # no @ imports (D-002)


def test_the_section_links_every_shipped_convention_and_nothing_else():
    links = set(re.findall(r"\]\(\.gw/conventions/([^)]+)\)", render_workspace_section(VALUES)))
    assert links == set(shipped_conventions())


def test_the_section_stays_under_budget():
    assert len(render_workspace_section(VALUES).encode()) <= SECTION_BUDGET_BYTES


def test_first_render_substitutes_every_placeholder():
    text = _render()
    assert "`Demo`" in text
    assert "2026-08-20" in text
    assert "okf/" in text
    assert ".gw/" in text
    assert "{{" not in text


def test_an_unset_topic_renders_without_raising():
    assert "(unset)" in _render(topic=None)


# --- what the shipped text teaches, wherever it now lives ---------------------


def test_a_custom_layout_is_named_not_assumed():
    text = _everything(bundle_dir="content", config_dir="control")
    assert "content/" in text
    assert "control/" in text


def test_a_configured_workflow_file_is_named_not_assumed():
    text = _everything(workflow_file="dispatch.yaml", workflow_local_file="dispatch.local.yaml")
    assert "dispatch.yaml" in text
    assert "dispatch.local.yaml" in text
    assert "workflow.yaml" not in text
    assert "workflow.local.yaml" not in text
    assert "{{" not in text


def test_a_subdirectory_workflow_file_is_named_in_every_mention():
    text = _everything(workflow_file="config/flow.yaml", workflow_local_file="config/flow.local.yaml")
    assert "config/flow.yaml" in text
    assert "config/flow.local.yaml" in text
    assert "workflow.yaml" not in text
    assert "workflow.local.yaml" not in text


def test_the_shipped_text_carries_no_machine_path_no_marker_and_no_legacy_skill_name():
    text = _render() + _everything()
    assert "/Users/" not in text
    assert "graph-works:auto" not in text
    assert "<!--" not in text
    assert "/graph-works:" not in text
    assert "/gw:" in render_workspace_section(VALUES)


def test_the_style_document_teaches_the_iso_log_heading():
    text = render_convention(STYLE_AND_LOG_CONVENTION, VALUES)
    assert "## YYYY-MM-DD" in text
    assert "[YYYY-MM-DD]" not in text
    assert "## Style" in text
    assert "## Log format" in text


def test_the_shipped_text_teaches_the_local_yaml_layer():
    assert "workspace.local.yaml" in _everything()


def test_the_section_teaches_workspace_commits():
    text = render_workspace_section(VALUES)
    assert "### Committing workspace changes" in text
    assert "under the workspace lock" in text
    assert ".gw/cache/" in text


def test_the_section_teaches_single_line_workspace_commit_subjects():
    text = render_workspace_section(VALUES)
    section = text[text.index("### Committing workspace changes") : text.index("### Where the detail lives")]
    assert "single-line" in section


def test_the_section_teaches_gw_commit_authority_and_pathspec_hand_edits():
    text = " ".join(render_workspace_section(VALUES).split())
    assert "gw verbs commit their own workspace writes" in text
    assert "workflow.workspace_commits" in text
    assert "Never use `git add -A` or `git commit -a`" in text
    assert "except for the pathspec-only commits below for writes no gw verb owns" in text
    assert "Never manually commit gw-owned writes" in text
    assert "no trailers" in text


def test_the_legacy_heading_constant_names_the_old_boundary():
    assert LEGACY_LOCAL_CONVENTIONS_HEADING == "## Local Conventions"


# --- the pointer --------------------------------------------------------------


def test_the_claude_pointer_is_one_line():
    assert CLAUDE_POINTER == "@AGENTS.md\n"


def test_the_shipped_claude_template_matches_the_pointer_constant():
    # `CLAUDE.md.template` is not read by any code path -- `CLAUDE_POINTER` is
    # used directly instead -- but it ships deliberately, for a human looking
    # for a template beside the other workspace templates. Nothing else pins
    # the two together, so a drift between them would go unnoticed.
    assert _CLAUDE_TEMPLATE_PATH.read_text(encoding="utf-8") == CLAUDE_POINTER
