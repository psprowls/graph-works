"""`render_launch`: resolved loadouts in, launch material out."""

from __future__ import annotations

from pathlib import Path

import pytest
from loadout_files import loadout
from loadouts_io import LaunchMaterial, Overrides, ResolvedLoadout, render_launch, resolve_loadout


def _resolve(folder: Path, name: str = "a") -> ResolvedLoadout:
    resolved = resolve_loadout(folder, name).resolved
    assert resolved is not None
    return resolved


def test_a_bare_claude_loadout_renders_nothing(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude")

    assert render_launch(_resolve(tmp_path)) == LaunchMaterial((), (), {}, {}, ())


def test_args_carry_model_effort_permission_mode_and_the_prompt_last(tmp_path: Path) -> None:
    loadout(
        tmp_path,
        "a.md",
        "agent: claude",
        "initial_prompt: Review the diff.",
        "permission_mode: plan",
        "effort: high",
        "model: opus",
    )

    material = render_launch(_resolve(tmp_path))

    assert material.args == ("--model", "opus", "--effort", "high", "--permission-mode", "plan", "Review the diff.")


def test_each_arg_appears_only_when_set(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "effort: low")

    assert render_launch(_resolve(tmp_path)).args == ("--effort", "low")


def test_path_plugins_become_absolute_plugin_dirs_and_refs_become_enabled_plugins(tmp_path: Path) -> None:
    loadout(
        tmp_path,
        "a.md",
        "agent: claude",
        "plugins:",
        "  - ./tools/one",
        "  - sp@market",
        "  - ./tools/one",
        "  - ../two",
    )

    material = render_launch(_resolve(tmp_path))

    assert material.plugin_dirs == (str(tmp_path / "tools" / "one"), str(tmp_path.parent / "two"))
    assert all(Path(entry).is_absolute() for entry in material.plugin_dirs)
    assert material.settings == {"enabledPlugins": {"sp@market": True}}
    assert material.warnings == ()


def test_disabled_plugins_are_false_and_win_over_an_enabled_ref_with_a_warning(tmp_path: Path) -> None:
    loadout(
        tmp_path,
        "a.md",
        "agent: claude",
        "plugins: [a@m, b@m]",
        "disable_plugins: [b@m, c@m]",
    )

    material = render_launch(_resolve(tmp_path))

    assert material.settings == {"enabledPlugins": {"a@m": True, "b@m": False, "c@m": False}}
    assert len(material.warnings) == 1
    assert "b@m" in material.warnings[0]


def test_output_style_and_skill_overrides_map_to_their_settings_keys(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "output_style: terse", "disable_skills: [orca-cli, other]")

    assert render_launch(_resolve(tmp_path)).settings == {
        "outputStyle": "terse",
        "skillOverrides": {"orca-cli": "off", "other": "off"},
    }


def test_each_context_script_is_one_session_start_entry_as_authored(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "context_scripts:", "  - echo one", "  - ./scripts/two.sh --flag")

    hooks = render_launch(_resolve(tmp_path)).settings["hooks"]

    assert hooks == {
        "SessionStart": [
            {"matcher": "startup", "hooks": [{"type": "command", "command": "echo one", "timeout": 30}]},
            {"matcher": "startup", "hooks": [{"type": "command", "command": "./scripts/two.sh --flag", "timeout": 30}]},
        ]
    }


def test_loadout_env_goes_into_settings_and_launch_env_stays_empty(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "env:", "  NAME: value", "  COUNT: 3", "  FLAG: true")

    material = render_launch(_resolve(tmp_path))

    assert material.env == {}
    assert material.settings == {"env": {"NAME": "value", "COUNT": "3", "FLAG": "true"}}


def test_the_raw_settings_overlay_is_laid_down_first_and_unclashing_keys_survive(tmp_path: Path) -> None:
    loadout(
        tmp_path,
        "a.md",
        "agent: claude",
        "output_style: terse",
        "settings:",
        "  includeCoAuthoredBy: false",
        "  enabledPlugins:",
        "    old@m: true",
        "  env:",
        "    KEPT: kept",
        "plugins: [new@m]",
    )

    material = render_launch(_resolve(tmp_path))

    assert material.settings == {
        "includeCoAuthoredBy": False,
        "enabledPlugins": {"old@m": True, "new@m": True},
        "env": {"KEPT": "kept"},
        "outputStyle": "terse",
    }
    assert material.warnings == ()


def test_a_key_set_by_overlay_and_modelled_field_warns_and_the_modelled_field_wins(tmp_path: Path) -> None:
    loadout(
        tmp_path,
        "a.md",
        "agent: claude",
        "output_style: terse",
        "plugins: [x@m]",
        "context_scripts: [echo hi]",
        "settings:",
        "  outputStyle: verbose",
        "  enabledPlugins:",
        "    x@m: false",
        "  hooks:",
        "    SessionStart: []",
        "    Stop: []",
    )

    material = render_launch(_resolve(tmp_path))

    assert material.settings["outputStyle"] == "terse"
    assert material.settings["enabledPlugins"] == {"x@m": True}
    hooks = material.settings["hooks"]
    assert isinstance(hooks, dict)
    assert hooks["Stop"] == []
    assert len(hooks["SessionStart"]) == 1
    assert len(material.warnings) == 3
    assert any("outputStyle" in warning for warning in material.warnings)
    assert any("x@m" in warning for warning in material.warnings)
    assert any("SessionStart" in warning for warning in material.warnings)


def test_a_loadout_with_every_field_set(tmp_path: Path) -> None:
    loadout(
        tmp_path,
        "a.md",
        "agent: claude",
        "model: opus",
        "effort: xhigh",
        "permission_mode: acceptEdits",
        "initial_prompt: Go.",
        "output_style: terse",
        "plugins: [./p, sp@m]",
        "disable_plugins: [off@m]",
        "disable_skills: [noisy]",
        "context_scripts: [echo ctx]",
        "env:",
        "  A: b",
        "settings:",
        "  theme: dark",
        "label: L",
        "description: D",
        "icon: i",
        "color: red",
    )

    material = render_launch(_resolve(tmp_path))

    assert material.args == ("--model", "opus", "--effort", "xhigh", "--permission-mode", "acceptEdits", "Go.")
    assert material.plugin_dirs == (str(tmp_path / "p"),)
    assert material.env == {}
    assert material.warnings == ()
    assert material.settings == {
        "theme": "dark",
        "outputStyle": "terse",
        "enabledPlugins": {"sp@m": True, "off@m": False},
        "skillOverrides": {"noisy": "off"},
        "hooks": {
            "SessionStart": [
                {"matcher": "startup", "hooks": [{"type": "command", "command": "echo ctx", "timeout": 30}]}
            ]
        },
        "env": {"A": "b"},
    }


def test_context_scripts_add_no_gw_command_and_no_path_entry(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "context_scripts: [./run.sh]")

    material = render_launch(_resolve(tmp_path))

    assert material.env == {}
    assert "env" not in material.settings
    assert material.settings["hooks"]["SessionStart"][0]["hooks"][0]["command"] == "./run.sh"


def test_rendering_is_pure_and_repeatable(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: claude", "model: m", "settings:", "  env:", "    X: '1'", "env:", "  Y: '2'")
    resolved = _resolve(tmp_path)

    first = render_launch(resolved)
    second = render_launch(resolved)

    assert first == second
    assert dict(resolved.values)["settings"] == {"env": {"X": "1"}}


def test_rendering_does_not_read_loadout_files(tmp_path: Path) -> None:
    path = loadout(tmp_path, "a.md", "agent: claude", "plugins: [./p]", "model: m")
    resolved = _resolve(tmp_path)
    path.unlink()

    assert render_launch(resolved).plugin_dirs == (str(tmp_path / "p"),)


def test_a_codex_loadout_renders_model_effort_prompt_and_env(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: codex", "model: gpt-x", "effort: high", "initial_prompt: do it", "env:", "  A: b")

    material = render_launch(_resolve(tmp_path))

    assert material.args == ("--model", "gpt-x", "-c", 'model_reasoning_effort="high"', "do it")
    assert material.env == {"A": "b"}
    assert (material.plugin_dirs, material.settings, material.warnings) == ((), {}, ())


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_a_prompt_starting_with_a_dash_follows_a_double_dash(tmp_path: Path, agent: str) -> None:
    loadout(tmp_path, "a.md", f"agent: {agent}", "model: m", "initial_prompt: '--help me'")

    args = render_launch(_resolve(tmp_path)).args

    assert args[-2:] == ("--", "--help me")


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_a_prompt_not_starting_with_a_dash_has_no_double_dash(tmp_path: Path, agent: str) -> None:
    loadout(tmp_path, "a.md", f"agent: {agent}", "initial_prompt: do it")

    assert render_launch(_resolve(tmp_path)).args == ("do it",)


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_an_empty_prompt_in_a_file_renders_no_positional_and_no_double_dash(tmp_path: Path, agent: str) -> None:
    loadout(tmp_path, "a.md", f"agent: {agent}", "model: m", "initial_prompt: ''")

    material = render_launch(_resolve(tmp_path))

    assert "" not in material.args
    assert "--" not in material.args
    assert material.prompt_args == ()


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_an_empty_prompt_override_renders_no_positional_and_no_double_dash(tmp_path: Path, agent: str) -> None:
    loadout(tmp_path, "a.md", f"agent: {agent}", "model: m", "initial_prompt: do it")
    resolved = resolve_loadout(tmp_path, "a", Overrides(initial_prompt="")).resolved
    assert resolved is not None

    material = render_launch(resolved)

    assert material.args == ("--model", "m")
    assert material.prompt_args == ()


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_prompt_args_is_the_positional_tail_of_args(tmp_path: Path, agent: str) -> None:
    loadout(tmp_path, "a.md", f"agent: {agent}", "model: m", "initial_prompt: go")
    plain = render_launch(_resolve(tmp_path))
    loadout(tmp_path, "b.md", f"agent: {agent}", "model: m", "initial_prompt: '-x'")
    dashed = render_launch(_resolve(tmp_path, "b"))

    assert plain.prompt_args == ("go",)
    assert plain.args[-1:] == ("go",)
    assert dashed.prompt_args == ("--", "-x")
    assert dashed.args[-2:] == ("--", "-x")


def test_a_codex_effort_is_a_escaped_toml_basic_string(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: codex", "effort: 'hi\"gh\\x'")

    assert render_launch(_resolve(tmp_path)).args == ("-c", 'model_reasoning_effort="hi\\"gh\\\\x"')


def test_a_codex_effort_control_characters_are_escaped(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: codex", 'effort: "a\\nb\\x01"')

    assert render_launch(_resolve(tmp_path)).args == ("-c", 'model_reasoning_effort="a\\nb\\u0001"')


def test_a_bare_codex_loadout_renders_nothing(tmp_path: Path) -> None:
    loadout(tmp_path, "a.md", "agent: codex")

    assert render_launch(_resolve(tmp_path)) == LaunchMaterial((), (), {}, {}, ())


_CODEX_DROPPED = (
    ("output_style", "output_style: terse"),
    ("plugins", "plugins: [a@b]"),
    ("disable_plugins", "disable_plugins: [c@d]"),
    ("disable_skills", "disable_skills: [s]"),
    ("context_scripts", "context_scripts: [./x.sh]"),
    ("permission_mode", "permission_mode: plan"),
    ("settings", "settings: {a: 1}"),
)


@pytest.mark.parametrize(("name", "line"), _CODEX_DROPPED)
def test_a_codex_loadout_drops_each_unsupported_field_with_one_warning(tmp_path: Path, name: str, line: str) -> None:
    loadout(tmp_path, "a.md", "agent: codex", line)

    material = render_launch(_resolve(tmp_path))

    assert (material.args, material.plugin_dirs, material.settings, material.env) == ((), (), {}, {})
    assert len(material.warnings) == 1
    assert f"`{name}`" in material.warnings[0]
    assert "codex" in material.warnings[0]


def test_a_claude_loadout_gets_no_unsupported_field_warning(tmp_path: Path) -> None:
    lines = [line for _, line in _CODEX_DROPPED]
    loadout(tmp_path, "a.md", "agent: claude", *lines)

    assert render_launch(_resolve(tmp_path)).warnings == ()
