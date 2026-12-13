"""`gw loadout list` delegates to the kernel adapter, projects through gw-wire and renders text."""

from __future__ import annotations

import json
from pathlib import Path

from gw_cli.cli import app
from gw_kernel.workspace.discovery import resolve
from gw_kernel.workspace.loadouts import run_loadout_list, run_loadout_show
from gw_wire.loadout import loadout_list_payload, loadout_show_payload
from loadouts_io import Overrides
from typer.testing import CliRunner

runner = CliRunner()


def _write(workspace: Path, filename: str, text: str) -> None:
    folder = workspace / "loadouts"
    folder.mkdir(exist_ok=True)
    (folder / filename).write_text(text, encoding="utf-8", newline="\n")


def _invoke(workspace: Path, *args: str):
    return runner.invoke(app, ["loadout", *args, "--workspace", str(workspace)])


def test_list_json_is_the_wire_projection_of_the_kernel_listing(workspace: Path) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nlabel: Reviewer\nicon: eye\ncolor: blue\n---\n")
    _write(workspace, "scratch.local.md", "---\nagent: codex\n---\n")

    result = _invoke(workspace, "list", "--json")

    assert result.exit_code == 0, result.output
    layout = resolve(workspace=str(workspace), cwd=workspace, environ={})
    assert json.loads(result.stdout) == loadout_list_payload(run_loadout_list(layout))
    reviewer = json.loads(result.stdout)["loadouts"][0]
    assert (reviewer["name"], reviewer["icon"], reviewer["color"]) == ("reviewer", "eye", "blue")


def test_list_text_shows_each_loadout_and_flags_one_with_errors(workspace: Path) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nlabel: Reviewer\ndescription: Reads diffs\n---\n")
    _write(workspace, "broken.md", "---\nmodel: x\n---\n")

    result = _invoke(workspace, "list")

    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    broken = next(line for line in lines if line.startswith("broken"))
    reviewer = next(line for line in lines if line.startswith("reviewer"))
    assert "ERRORS" in broken
    assert "missing field `agent`" in result.stdout
    assert "ERRORS" not in reviewer
    for part in ("Reviewer", "Reads diffs", "claude", "shared"):
        assert part in reviewer


def test_a_workspace_without_a_loadouts_folder_lists_nothing(workspace: Path) -> None:
    text = _invoke(workspace, "list")
    as_json = _invoke(workspace, "list", "--json")

    assert text.exit_code == 0, text.output
    assert text.stdout.strip() == "No loadouts."
    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.stdout) == {"loadouts": [], "findings": []}


def test_show_json_is_the_wire_projection_of_the_kernel_resolution(workspace: Path) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nmodel: opus\neffort: high\n---\n")

    result = _invoke(workspace, "show", "reviewer", "--model", "haiku", "--json")

    assert result.exit_code == 0, result.output
    layout = resolve(workspace=str(workspace), cwd=workspace, environ={})
    shown = run_loadout_show(layout, "reviewer", Overrides(model="haiku"))
    expected = loadout_show_payload(shown.resolution, shown.rendering_warnings)
    assert json.loads(result.stdout) == expected
    assert expected["ok"] is True


def test_show_prompt_replaces_the_initial_prompt_and_names_the_override_as_its_source(workspace: Path) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\ninitial_prompt: old\n---\n")

    result = _invoke(workspace, "show", "reviewer", "--prompt", "hi", "--json")

    assert result.exit_code == 0, result.output
    resolved = json.loads(result.stdout)["resolved"]
    assert resolved["values"]["initial_prompt"] == "hi"
    assert resolved["sources"]["initial_prompt"]["kind"] == "override"


def test_show_prompt_may_be_empty(workspace: Path) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\ninitial_prompt: old\n---\n")

    result = _invoke(workspace, "show", "reviewer", "--prompt", "", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["resolved"]["values"]["initial_prompt"] == ""


def test_show_initial_prompt_is_an_unknown_option(workspace: Path) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\n---\n")

    result = _invoke(workspace, "show", "reviewer", "--initial-prompt", "x")

    assert result.exit_code == 2
    assert "No such option" in result.output


def test_show_json_masks_env_values_and_keeps_the_names(workspace: Path) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nenv:\n  TOKEN: s3cret\n---\n")

    result = _invoke(workspace, "show", "reviewer", "--json")

    assert result.exit_code == 0, result.output
    assert "s3cret" not in result.stdout
    assert json.loads(result.stdout)["resolved"]["values"]["env"] == {"TOKEN": "<set>"}


def test_show_text_prints_each_value_with_its_source_and_the_hash(workspace: Path) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nmodel: opus\nplugins: [x@m]\nenv:\n  A: '1'\n---\nprose\n")

    result = _invoke(workspace, "show", "reviewer", "--effort", "low")

    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    model = next(line for line in lines if line.lstrip().startswith("model"))
    effort = next(line for line in lines if line.lstrip().startswith("effort"))
    assert "opus" in model and "reviewer.md (shared)" in model
    assert "low" in effort and "override" in effort
    assert any("x@m" in line for line in lines)
    assert any(line.lstrip().startswith("A") and "reviewer.md" in line for line in lines)
    assert "the body is not sent to the agent" in result.stdout
    assert "hash" in result.stdout


def test_show_exits_non_zero_and_names_the_findings_when_it_cannot_resolve(workspace: Path) -> None:
    _write(workspace, "broken.md", "---\nmodel: x\n---\n")

    text = _invoke(workspace, "show", "broken")
    unknown = _invoke(workspace, "show", "nope", "--json")

    assert text.exit_code != 0
    assert "missing field `agent`" in text.output
    assert unknown.exit_code != 0
    payload = json.loads(unknown.stdout)
    assert payload["ok"] is False
    assert "nope" in payload["findings"][0]["message"]


def test_show_writes_nothing_and_prints_no_launch_arguments(workspace: Path) -> None:
    _write(workspace, "reviewer.md", "---\nagent: claude\nmodel: opus\n---\n")
    before = sorted(p.relative_to(workspace) for p in workspace.rglob("*"))

    result = _invoke(workspace, "show", "reviewer")

    assert result.exit_code == 0, result.output
    assert sorted(p.relative_to(workspace) for p in workspace.rglob("*")) == before
    assert "--model" not in result.stdout


def test_show_prints_the_rendering_warnings_in_text_and_json_but_no_arguments(workspace: Path) -> None:
    _write(
        workspace,
        "clash.md",
        "---\nagent: claude\nmodel: opus\noutput_style: terse\nsettings:\n  outputStyle: verbose\n---\n",
    )

    text = _invoke(workspace, "show", "clash")
    as_json = _invoke(workspace, "show", "clash", "--json")

    assert text.exit_code == 0, text.output
    assert "settings key outputStyle" in text.stdout
    assert "--model" not in text.stdout
    payload = json.loads(as_json.stdout)
    assert payload["rendering_warnings"] == [
        "settings key outputStyle is set by the overlay and by a loadout field; the field wins"
    ]
    assert "args" not in payload


def test_the_group_has_no_args_help(workspace: Path) -> None:
    result = runner.invoke(app, ["loadout", "--help"])

    assert result.exit_code == 0
    assert "list" in result.stdout


def test_validate_exits_zero_with_only_warnings_and_prints_them(workspace: Path) -> None:
    from gw_kernel.workspace.loadouts import run_loadout_validate
    from gw_wire.loadout import loadout_validate_payload

    _write(workspace, "ok.md", "---\nagent: claude\n---\nsome prose\n")
    _write(workspace, "Bad Name.md", "---\nagent: claude\n---\n")

    text = _invoke(workspace, "validate")
    as_json = _invoke(workspace, "validate", "--json")

    assert text.exit_code == 0, text.output
    assert "warning" in text.stdout
    assert "Bad Name.md" in text.stdout
    assert as_json.exit_code == 0, as_json.output
    layout = resolve(workspace=str(workspace), cwd=workspace, environ={})
    assert json.loads(as_json.stdout) == loadout_validate_payload(run_loadout_validate(layout))


def test_validate_exits_non_zero_when_a_finding_is_an_error(workspace: Path) -> None:
    _write(workspace, "broken.md", "---\nagent: claude\nplugins: [nope]\n---\n")
    _write(workspace, "shared.md", "---\nagent: claude\n---\n")
    _write(workspace, "shared.local.md", "---\nagent: bogus\n---\n")

    text = _invoke(workspace, "validate")
    as_json = _invoke(workspace, "validate", "--json")

    assert text.exit_code != 0
    assert "error" in text.stdout
    assert as_json.exit_code != 0
    payload = json.loads(as_json.stdout)
    assert payload["ok"] is False
    assert payload["errors"] == 2


def test_validate_writes_nothing(workspace: Path) -> None:
    _write(workspace, "a.md", "---\nagent: claude\n---\n")
    before = sorted(p for p in workspace.rglob("*"))

    _invoke(workspace, "validate")

    assert sorted(p for p in workspace.rglob("*")) == before
