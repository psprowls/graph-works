"""How a resumed session is expressed for each agent (`render_resume`)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from loadout_files import loadout
from loadouts_io import ResolvedLoadout, join_launch, render_launch, render_resume, resolve_loadout


def _resolve(folder: Path, name: str = "a") -> ResolvedLoadout:
    resolved = resolve_loadout(folder, name).resolved
    assert resolved is not None
    return resolved


def test_claude_resumes_with_the_loadouts_flags_and_never_its_initial_prompt(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "model: opus", "effort: high", "initial_prompt: go")

    without = render_resume(_resolve(tmp_path), None, None)
    with_conversation = render_resume(_resolve(tmp_path), "abc-123", None)

    assert without.args == ("--model", "opus", "--effort", "high", "--resume")
    assert with_conversation.args == ("--model", "opus", "--effort", "high", "--resume", "abc-123")
    assert "go" not in without.args + with_conversation.args
    assert without.prompt_args == with_conversation.prompt_args == ()


def test_claude_sends_the_prompt_as_the_next_message_only_with_a_conversation(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "model: opus", "initial_prompt: go")
    resolved = _resolve(tmp_path)

    material = render_resume(resolved, "abc", "and then?")
    dashed = render_resume(resolved, "abc", "-x")
    unattached = render_resume(resolved, None, "and then?")

    assert material.args == ("--model", "opus", "--resume", "abc", "and then?")
    assert material.prompt_args == ("and then?",)
    assert dashed.args[-2:] == ("--", "-x")
    assert dashed.prompt_args == ("--", "-x")
    assert "and then?" not in unattached.args


def test_claude_keeps_plugins_settings_and_warnings_of_a_launch(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    lines = ("agent: claude", "plugins: [./p]", "output_style: A", "settings: {outputStyle: B}", "initial_prompt: go")
    loadout(tmp_path, "a.md", *lines)
    resolved = _resolve(tmp_path)
    launch = render_launch(resolved)

    material = render_resume(resolved, "abc", "next")

    assert material.plugin_dirs == launch.plugin_dirs
    assert material.settings == launch.settings
    assert material.warnings == launch.warnings
    assert join_launch(material, "/s.json") == [
        "--resume",
        "abc",
        "--plugin-dir",
        launch.plugin_dirs[0],
        "--settings",
        "/s.json",
        "next",
    ]


def test_codex_resumes_through_its_subcommand_with_the_same_flags(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: codex", "model: gpt", "effort: high", "initial_prompt: go", "env:", "  A: b")
    resolved = _resolve(tmp_path)
    flags = ("resume", "--model", "gpt", "-c", 'model_reasoning_effort="high"')

    picker = render_resume(resolved, None, None)
    direct = render_resume(resolved, "sess", None)
    prompted = render_resume(resolved, "sess", "next")

    assert picker.args == flags
    assert direct.args == (*flags, "sess")
    assert prompted.args == (*flags, "sess", "next")
    assert prompted.prompt_args == ("sess", "next")
    assert picker.env == direct.env == {"A": "b"}


def test_codex_guards_a_dashed_positional_with_a_double_dash(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: codex", "model: gpt")

    material = render_resume(_resolve(tmp_path), "sess", "-x")

    assert material.args == ("resume", "--model", "gpt", "--", "sess", "-x")
    assert material.prompt_args == ("--", "sess", "-x")


def test_codex_keeps_its_dropped_field_warnings(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: codex", "output_style: A")

    (warning,) = render_resume(_resolve(tmp_path), None, None).warnings

    assert "`output_style`" in warning


def test_another_agent_has_no_resume_rendering(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude")

    material = render_resume(replace(_resolve(tmp_path), agent="gemini"), None, None)  # type: ignore[arg-type]

    assert material.args == ()
    assert "gemini" in material.warnings[0]
