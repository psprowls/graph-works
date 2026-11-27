"""The workspace convention sub-documents: the shipped set, each rendered
clean, the style-and-log document the prompt reader depends on, and the
generated-file notice that marks a file as gw's."""

from __future__ import annotations

import pytest
from gw_kernel.workspace.context_seed import (
    STYLE_AND_LOG_CONVENTION,
    ContextValues,
    is_generated_convention,
    render_convention,
    shipped_conventions,
)

VALUES = ContextValues(
    topic="Demo",
    initialized_at="2026-08-20",
    bundle_dir="okf",
    config_dir=".gw",
    workflow_file="workflow.yaml",
    workflow_local_file="workflow.local.yaml",
)


def test_the_shipped_set_is_the_seven_documents() -> None:
    assert shipped_conventions() == (
        "bundle.md",
        "cli.md",
        "frontmatter.md",
        "layout.md",
        "pipeline.md",
        "style-and-log.md",
        "wiki-operations.md",
    )
    assert STYLE_AND_LOG_CONVENTION in shipped_conventions()


@pytest.mark.parametrize("name", shipped_conventions())
def test_every_convention_renders_clean(name: str) -> None:
    text = render_convention(name, VALUES)
    assert text.startswith("# ")
    assert "{{" not in text and "<!--" not in text and "/Users/" not in text
    assert not text.startswith("---")  # no frontmatter
    assert is_generated_convention(text)
    assert text.endswith("\n") and not text.endswith("\n\n")


def test_style_and_log_carries_both_headings_and_the_iso_log_heading() -> None:
    text = render_convention("style-and-log.md", VALUES)
    lines = text.splitlines()
    assert "## Log format" in lines and "## Style" in lines
    assert "## YYYY-MM-DD" in text and "[YYYY-MM-DD]" not in text


def test_an_unknown_name_is_refused() -> None:
    with pytest.raises(ValueError):
        render_convention("nope.md", VALUES)


def test_a_hand_written_file_is_not_generated() -> None:
    assert not is_generated_convention("# Mine\n\nnotes\n")
