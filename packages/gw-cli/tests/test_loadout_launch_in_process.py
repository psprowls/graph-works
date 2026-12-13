"""`gw loadout launch` in this process: the process boundary (`claude_launch.start`) is replaced by a recorder.

The pseudo-terminal suite (`test_loadout_launch.py`) proves the real start; its subprocesses are not measured
by coverage, so these tests walk every branch of the verb in process.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest
from gw_cli import claude_launch
from gw_cli.cli import app
from gw_cli.loadout_cli import launching, rendering
from gw_kernel.workspace.layout import layout_for
from gw_wire.loadout import loadout_launch_preview_payload
from typer.testing import CliRunner, Result

runner = CliRunner()


class _Terminal:
    def isatty(self) -> bool:
        return True


class _Pipe:
    def isatty(self) -> bool:
        return False


def _loadout(workspace: Path, name: str, *lines: str, agent: str = "claude") -> None:
    folder = workspace / "loadouts"
    folder.mkdir(exist_ok=True)
    front = "".join(f"{line}\n" for line in lines)
    (folder / f"{name}.md").write_text(f"---\nagent: {agent}\n{front}---\n", encoding="utf-8", newline="\n")


class _Start:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], str, Mapping[str, str] | None]] = []
        self.result: int | OSError = 0

    def __call__(
        self, program: str, args: Sequence[str], *, name: str = "claude", env: Mapping[str, str] | None = None
    ) -> int:
        self.calls.append((program, list(args), name, env))
        if isinstance(self.result, OSError):
            raise self.result
        return self.result


@pytest.fixture
def agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Start:
    program = tmp_path / "bin" / "claude"
    program.parent.mkdir()
    for stand_in in (program, program.with_name("codex")):
        stand_in.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
        stand_in.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent))
    monkeypatch.setattr(launching, "sys", SimpleNamespace(stdin=_Terminal(), stdout=_Terminal()))
    recorder = _Start()
    monkeypatch.setattr(claude_launch, "start", recorder)
    return recorder


def _launch(workspace: Path, *args: str, name: str = "reviewer") -> Result:
    return runner.invoke(app, ["loadout", "launch", name, *args, "--workspace", str(workspace)])


def test_the_agent_starts_with_the_joined_arguments_and_the_settings_file(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: go", "env:", "  TOKEN: sekrit")

    result = _launch(workspace, "--effort", "low")

    assert result.exit_code == 0, result.output
    ((program, args, name, env),) = agent.calls
    assert Path(program).name == "claude"
    assert name == "claude"
    assert env is None
    settings = layout_for(workspace).cache_dir / "loadouts" / "settings"
    assert args[:4] == ["--model", "opus", "--effort", "low"]
    assert args[4] == "--settings"
    assert Path(args[5]).parent == settings
    assert args[6:] == ["go"]
    assert "sekrit" not in result.output


def test_warnings_are_printed_before_the_start(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "output_style: A", "settings:", "  outputStyle: B")

    result = _launch(workspace)

    assert "warning: settings key outputStyle is set by the overlay" in result.output
    assert len(agent.calls) == 1


def test_a_child_agents_exit_code_is_passed_on(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    agent.result = 9
    assert _launch(workspace).exit_code == 9


def test_an_agent_that_cannot_start_is_one_error_line(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    agent.result = PermissionError(13, "Permission denied")

    result = _launch(workspace)

    assert result.exit_code == claude_launch.NOT_STARTED_EXIT
    assert "could not start" in result.output
    assert "Permission denied" in result.output


def test_a_loadout_with_errors_starts_nothing(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: [a]")

    result = _launch(workspace)

    assert result.exit_code == 1
    assert "cannot launch loadout 'reviewer'" in result.output
    assert agent.calls == []


def test_a_codex_loadout_starts_codex_with_its_env_laid_over_the_callers_and_no_settings_file(
    workspace: Path, agent: _Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = ("model: gpt", "effort: high", "initial_prompt: go", "env:", "  TOKEN: sekrit")
    _loadout(workspace, "reviewer", *lines, agent="codex")
    monkeypatch.setenv("KEPT", "yes")
    monkeypatch.setenv("TOKEN", "from-the-caller")

    result = _launch(workspace)

    assert result.exit_code == 0, result.output
    ((program, args, name, env),) = agent.calls
    assert Path(program).name == "codex"
    assert name == "codex"
    assert args == ["--model", "gpt", "-c", 'model_reasoning_effort="high"', "go"]
    assert env is not None
    assert env["TOKEN"] == "sekrit"
    assert env["KEPT"] == "yes"
    assert "sekrit" not in result.output
    assert not (layout_for(workspace).cache_dir / "loadouts" / "settings").exists()


def test_a_codex_loadouts_dropped_fields_are_warnings(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "output_style: A", "permission_mode: plan", agent="codex")

    result = _launch(workspace)

    assert "warning: `output_style` is set, but codex cannot honour it; it is dropped at launch" in result.output
    assert "warning: `permission_mode` is set, but codex cannot honour it; it is dropped at launch" in result.output
    assert len(agent.calls) == 1


def test_no_codex_on_path_exits_127_with_one_line(
    workspace: Path, agent: _Start, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loadout(workspace, "reviewer", agent="codex")
    (tmp_path / "bin" / "codex").unlink()

    result = _launch(workspace)

    assert result.exit_code == claude_launch.NO_CLAUDE_EXIT
    assert result.output.strip().splitlines() == ["Error: no `codex` found on PATH"]
    assert agent.calls == []


def test_a_loadout_for_another_agent_is_refused(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", agent="gemini")
    result = _launch(workspace)
    assert result.exit_code != 0
    assert agent.calls == []


def test_no_claude_on_path_exits_127_with_one_line(
    workspace: Path, agent: _Start, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))

    result = _launch(workspace)

    assert result.exit_code == claude_launch.NO_CLAUDE_EXIT
    assert result.output.strip().splitlines() == ["Error: no `claude` found on PATH"]


def test_without_a_terminal_nothing_is_written(workspace: Path, agent: _Start, monkeypatch: pytest.MonkeyPatch) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    monkeypatch.setattr(launching, "sys", SimpleNamespace(stdin=_Terminal(), stdout=_Pipe()))

    result = _launch(workspace)

    assert result.exit_code == 1
    assert "--worktree" in result.output
    assert "--dry-run" in result.output
    assert not (layout_for(workspace).cache_dir / "loadouts").exists()


def test_an_unwritable_snapshot_folder_is_an_error_and_starts_nothing(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    cache = layout_for(workspace).cache_dir
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "loadouts").write_text("a file, not a folder", encoding="utf-8")

    result = _launch(workspace)

    assert result.exit_code == 1
    assert "could not write the launch snapshot" in result.output
    assert agent.calls == []


MARK_A = "marker-loadout-env-91"
MARK_B = "marker-overlay-env-92"
_ENV_LINES = ("env:", f"  TOKEN: {MARK_A}", "settings:", "  env:", f"    OTHER: {MARK_B}", "  outputStyle: terse")


def _tree(workspace: Path) -> list[Path]:
    return sorted(workspace.rglob("*"))


def test_dry_run_json_matches_what_a_real_launch_passes_for_claude(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: go", *_ENV_LINES)

    dry = runner.invoke(app, ["loadout", "launch", "reviewer", "--dry-run", "--json", "--workspace", str(workspace)])
    assert _launch(workspace, "--effort", "low").exit_code == 0
    dry_low = runner.invoke(
        app, ["loadout", "launch", "reviewer", "--effort", "low", "--dry-run", "--json", "--workspace", str(workspace)]
    )

    assert dry.exit_code == 0, dry.output
    ((_, real_args, _, _),) = agent.calls
    shown = json.loads(dry_low.stdout)
    assert shown["args"] == real_args
    assert shown["program"] == "claude"
    settings_file = Path(real_args[real_args.index("--settings") + 1])
    real_settings = json.loads(settings_file.read_text(encoding="utf-8"))
    assert shown["settings"] == {**real_settings, "env": {"TOKEN": "<set>", "OTHER": "<set>"}}
    assert json.loads(dry.stdout)["args"] != real_args  # the override made the difference


def test_dry_run_json_matches_what_a_real_launch_passes_for_codex(workspace: Path, agent: _Start) -> None:
    lines = ("model: gpt", "effort: high", "initial_prompt: go", "env:", f"  TOKEN: {MARK_A}")
    _loadout(workspace, "reviewer", *lines, agent="codex")

    dry = runner.invoke(app, ["loadout", "launch", "reviewer", "--dry-run", "--json", "--workspace", str(workspace)])
    real = _launch(workspace)

    assert real.exit_code == 0, real.output
    ((_, real_args, _, env),) = agent.calls
    shown = json.loads(dry.stdout)
    assert shown["args"] == real_args
    assert shown["program"] == "codex"
    assert shown["settings"] == {}
    assert shown["env"] == {"TOKEN": "<set>"}
    assert env is not None
    assert env["TOKEN"] == MARK_A


@pytest.mark.parametrize("agent_name", ["claude", "codex"])
def test_dry_run_shows_no_env_value_in_text_or_json(workspace: Path, agent: _Start, agent_name: str) -> None:
    lines = _ENV_LINES if agent_name == "claude" else ("env:", f"  TOKEN: {MARK_A}")
    _loadout(workspace, "reviewer", *lines, agent=agent_name)

    for extra in ([], ["--json"]):
        argv = ["loadout", "launch", "reviewer", "--dry-run", *extra, "--workspace", str(workspace)]
        result = runner.invoke(app, argv)
        assert result.exit_code == 0, result.output
        assert MARK_A not in result.output
        assert MARK_B not in result.output
        assert "<set>" in result.output
    assert agent.calls == []


def test_dry_run_text_names_the_program_arguments_settings_env_and_warnings(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: opus", "output_style: A", *_ENV_LINES)

    result = runner.invoke(app, ["loadout", "launch", "reviewer", "--dry-run", "--workspace", str(workspace)])

    assert result.exit_code == 0, result.output
    assert "program: claude" in result.stdout
    assert "args: --model opus --settings " in result.stdout
    assert '"outputStyle": "A"' in result.stdout
    assert '"OTHER": "<set>"' in result.stdout
    assert '"TOKEN": "<set>"' in result.stdout
    assert "warning: settings key outputStyle is set by the overlay and by a loadout field" in result.output


def test_the_preview_text_names_the_folder_a_terminal_would_open_in() -> None:
    preview = loadout_launch_preview_payload(
        program="claude", args=[], settings={}, env_names=[], warnings=[], snapshot_hash="0" * 64, folder="/work"
    )
    assert "folder: /work" in rendering.preview_text(preview)


def test_dry_run_writes_nothing_and_starts_nothing(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: opus", *_ENV_LINES)
    before = _tree(workspace)

    result = runner.invoke(app, ["loadout", "launch", "reviewer", "--dry-run", "--workspace", str(workspace)])

    assert result.exit_code == 0, result.output
    assert _tree(workspace) == before
    assert agent.calls == []


def test_dry_run_needs_no_terminal_and_no_program_and_takes_the_overrides(
    workspace: Path, agent: _Start, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: go")
    monkeypatch.setattr(launching, "sys", SimpleNamespace(stdin=_Pipe(), stdout=_Pipe()))
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))

    overrides = ["--model", "m", "--effort", "e", "--prompt", ""]
    result = runner.invoke(
        app, ["loadout", "launch", "reviewer", *overrides, "--dry-run", "--json", "--workspace", str(workspace)]
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["args"] == ["--model", "m", "--effort", "e"]


def test_json_without_dry_run_is_refused_and_says_why(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = runner.invoke(app, ["loadout", "launch", "reviewer", "--json", "--workspace", str(workspace)])

    assert result.exit_code == 2
    assert "--dry-run" in result.stdout
    assert "agent owns the output" in result.stdout
    assert agent.calls == []


def test_dry_run_of_a_loadout_with_errors_reports_them_as_text_and_as_json_and_fails(
    workspace: Path, agent: _Start
) -> None:
    _loadout(workspace, "reviewer", "model: [a]")
    base = ["loadout", "launch", "reviewer", "--dry-run", "--workspace", str(workspace)]

    text = runner.invoke(app, base)
    data = runner.invoke(app, [*base, "--json"])

    assert text.exit_code == 1
    assert "cannot launch loadout 'reviewer'" in text.output
    assert data.exit_code == 1
    assert json.loads(data.stdout)["error"]["payload"]["findings"]


def test_dry_run_of_a_loadout_for_another_agent_is_refused(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", agent="gemini")
    result = runner.invoke(app, ["loadout", "launch", "reviewer", "--dry-run", "--workspace", str(workspace)])
    assert result.exit_code != 0


def test_an_unwritable_settings_folder_is_an_error_and_starts_nothing(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "env:", "  A: b")
    folder = layout_for(workspace).cache_dir / "loadouts"
    folder.mkdir(parents=True)
    (folder / "settings").write_text("a file, not a folder", encoding="utf-8")

    result = _launch(workspace)

    assert result.exit_code == 1
    assert "could not write the private settings file" in result.output
    assert agent.calls == []
