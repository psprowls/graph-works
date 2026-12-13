"""`gw loadout resume --worktree` and `--prompt-file` in this process: the Orca port and the agent start are recorders.

The process suite (`test_loadout_resume_worktree.py`) proves the real tab command; its subprocesses are not measured by
coverage, so these tests walk every branch in process.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest
from gw_cli import claude_launch
from gw_cli.cli import app
from gw_cli.loadout_cli import launching
from gw_kernel.workspace.launch_prompts import prompts_dir
from gw_kernel.workspace.launch_snapshots import list_launch_snapshots
from gw_kernel.workspace.layout import layout_for
from typer.testing import CliRunner, Result
from workflow_orca import OrcaCliError, OrcaCliPort

runner = CliRunner()

PROMPT = 'first line\nit\'s "quoted" $HOME `x`\n'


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


class _Orca:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.raises: Exception | None = None
        self.seen_prompt_files: list[list[Path]] = []
        self.prompts: Path | None = None

    def terminal_create(self, folder: str, *, command: str, title: str, focus: bool = False) -> str:
        self.calls.append((folder, {"command": command, "title": title, "focus": focus}))
        assert self.prompts is not None
        self.seen_prompt_files.append(sorted(self.prompts.glob("*")) if self.prompts.exists() else [])
        if self.raises is not None:
            raise self.raises
        return "term_9"

    @property
    def command(self) -> list[str]:
        return shlex.split(str(self.calls[-1][1]["command"]))


class _Start:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], str, Mapping[str, str] | None]] = []

    def __call__(
        self, program: str, args: Sequence[str], *, name: str = "claude", env: Mapping[str, str] | None = None
    ) -> int:
        self.calls.append((program, list(args), name, env))
        return 0


@pytest.fixture
def orca(workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Orca:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("orca", "claude", "codex"):
        (bin_dir / name).write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    recorder = _Orca()
    recorder.prompts = prompts_dir(layout_for(workspace))
    monkeypatch.setattr(OrcaCliPort, "terminal_create", lambda self, *a, **k: recorder.terminal_create(*a, **k))
    return recorder


@pytest.fixture
def started(orca: _Orca, monkeypatch: pytest.MonkeyPatch) -> _Start:
    monkeypatch.setattr(launching, "sys", SimpleNamespace(stdin=_Terminal(), stdout=_Terminal()))
    recorder = _Start()
    monkeypatch.setattr(claude_launch, "start", recorder)
    return recorder


def _hash(workspace: Path) -> str:
    (entry,) = list_launch_snapshots(layout_for(workspace))
    return entry.content_hash


def _launch_tab(workspace: Path, folder: Path) -> str:
    argv = ["loadout", "launch", "reviewer", "--worktree", str(folder), "--workspace", str(workspace)]
    assert runner.invoke(app, argv).exit_code == 0
    return _hash(workspace)


def _resume_tab(workspace: Path, folder: Path, *args: str) -> Result:
    argv = ["loadout", "resume", *args, "--worktree", str(folder), "--workspace", str(workspace)]
    return runner.invoke(app, argv)


def _prompt_files(workspace: Path) -> list[Path]:
    folder = prompts_dir(layout_for(workspace))
    return sorted(folder.glob("*")) if folder.exists() else []


# --- the tab command ------------------------------------------------------------------


def test_the_command_names_the_workspace_and_the_full_hash_and_a_conversation_with_a_space(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "label: Pretty")
    content_hash = _launch_tab(workspace, tmp_path)

    result = _resume_tab(workspace, tmp_path, content_hash[:8], "my conversation")

    assert result.exit_code == 0, result.output
    assert f"opened terminal term_9 in {tmp_path.resolve()}" in result.stdout
    ((folder, call), _) = orca.calls
    assert folder == str(tmp_path.resolve())
    assert call["title"] == "Pretty"
    assert call["focus"] is False
    assert orca.command == [
        "gw",
        "loadout",
        "resume",
        content_hash,
        "my conversation",
        "--workspace",
        str(workspace.resolve()),
    ]
    assert _prompt_files(workspace) == []


def test_without_a_conversation_the_command_has_none(workspace: Path, orca: _Orca, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    content_hash = _launch_tab(workspace, tmp_path)

    assert _resume_tab(workspace, tmp_path, "reviewer").exit_code == 0

    assert orca.command == ["gw", "loadout", "resume", content_hash, "--workspace", str(workspace.resolve())]


def test_focus_and_json_behave_as_for_launch(workspace: Path, orca: _Orca, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "output_style: A", "settings:", "  outputStyle: B")
    content_hash = _launch_tab(workspace, tmp_path)

    result = _resume_tab(workspace, tmp_path, "reviewer", "--focus", "--json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["handle"] == "term_9"
    assert payload["snapshot_hash"] == content_hash
    assert payload["title"] == "reviewer"
    assert orca.calls[-1][1]["focus"] is True


def test_a_prompt_travels_in_an_owner_only_file_and_is_in_no_command(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    _launch_tab(workspace, tmp_path)

    result = _resume_tab(workspace, tmp_path, "reviewer", "conv", "--prompt", PROMPT)

    assert result.exit_code == 0, result.output
    command = str(orca.calls[-1][1]["command"])
    assert "first line" not in command
    assert "quoted" not in command
    (path,) = _prompt_files(workspace)
    assert orca.seen_prompt_files[-1] == [path]  # it existed before the tab was asked for
    assert path.read_bytes() == PROMPT.encode("utf-8")
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert orca.command[-2:] == ["--prompt-file", str(path)]
    assert orca.command[-4:-2] == ["--workspace", str(workspace.resolve())]
    assert "first line" not in result.output


def test_an_orca_failure_deletes_the_prompt_file(workspace: Path, orca: _Orca, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    _launch_tab(workspace, tmp_path)
    orca.raises = OrcaCliError(["orca"], returncode=1, stderr="", code="runtime_unavailable")

    result = _resume_tab(workspace, tmp_path, "reviewer", "conv", "--prompt", PROMPT)

    assert result.exit_code == 1
    assert "Orca is not running" in result.output
    assert len(orca.seen_prompt_files[-1]) == 1
    assert _prompt_files(workspace) == []


def test_orca_not_installed_is_refused_before_anything_is_written(
    workspace: Path, orca: _Orca, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))

    result = _resume_tab(workspace, tmp_path, "reviewer", "conv", "--prompt", "x")

    assert result.exit_code == 1
    assert "Orca is not installed" in result.output
    assert not (layout_for(workspace).cache_dir / "loadouts").exists()


def test_a_name_with_no_snapshot_resolves_writes_one_and_warns_before_the_tab_opens(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = _resume_tab(workspace, tmp_path, "reviewer", "conv")

    assert result.exit_code == 0, result.output
    assert "warning: no launch snapshot of loadout 'reviewer'; resolved the loadout file" in result.output
    assert orca.command[3] == _hash(workspace)


def test_a_hash_with_no_snapshot_is_refused_and_no_tab_opens(workspace: Path, orca: _Orca, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = _resume_tab(workspace, tmp_path, "a" * 64, "conv", "--prompt", "x")

    assert result.exit_code == 1
    assert orca.calls == []
    assert not (layout_for(workspace).cache_dir / "loadouts").exists()


def test_a_snapshot_of_another_agent_opens_no_tab_and_writes_no_prompt(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", agent="gemini")

    result = _resume_tab(workspace, tmp_path, "reviewer", "conv", "--prompt", "x")

    assert result.exit_code != 0
    assert orca.calls == []
    assert _prompt_files(workspace) == []


def test_dry_run_shows_the_folder_and_writes_no_prompt_file_and_opens_no_tab(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    content_hash = _launch_tab(workspace, tmp_path)
    tree = sorted(workspace.rglob("*"))

    result = _resume_tab(workspace, tmp_path, "reviewer", "conv", "--prompt", PROMPT, "--dry-run", "--json")

    assert result.exit_code == 0, result.output
    shown = json.loads(result.stdout)
    assert shown["folder"] == str(tmp_path.resolve())
    assert shown["snapshot_hash"] == content_hash
    assert len(orca.calls) == 1  # only the launch's tab
    assert sorted(workspace.rglob("*")) == tree


def test_a_folder_that_does_not_exist_is_refused_before_anything_is_written(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = _resume_tab(workspace, tmp_path / "nope", "reviewer", "conv", "--prompt", "x")

    assert result.exit_code == 1
    assert "does not exist" in result.output
    assert orca.calls == []
    assert not (layout_for(workspace).cache_dir / "loadouts").exists()


def test_the_usage_errors(workspace: Path, orca: _Orca, tmp_path: Path) -> None:
    focus = runner.invoke(app, ["loadout", "resume", "reviewer", "--focus", "--workspace", str(workspace)])
    json_alone = runner.invoke(app, ["loadout", "resume", "reviewer", "--json", "--workspace", str(workspace)])
    no_conversation = _resume_tab(workspace, tmp_path, "reviewer", "--prompt", "x")

    assert focus.exit_code == json_alone.exit_code == no_conversation.exit_code == 2
    assert "--focus needs --worktree" in focus.output
    assert "--worktree" in json_alone.output
    assert "--prompt needs a conversation" in no_conversation.output
    assert orca.calls == []


def test_a_conversation_that_starts_with_a_dash_is_refused_before_anything_is_written_or_a_tab_opens(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    argv = ["loadout", "resume", "--worktree", str(tmp_path), "--workspace", str(workspace), "--", "reviewer", "-abc"]

    result = runner.invoke(app, argv)

    assert result.exit_code == 2
    assert "conversation" in result.output
    assert orca.calls == []
    assert not (layout_for(workspace).cache_dir / "loadouts").exists()


# --- --prompt-file: the session start inside the tab ----------------------------------


def _handoff(workspace: Path, text: str) -> Path:
    from gw_kernel.workspace.launch_prompts import write_prompt_handoff

    return write_prompt_handoff(layout_for(workspace), text)


def _tab_side(workspace: Path, content_hash: str, *args: str) -> Result:
    argv = ["loadout", "resume", content_hash, *args, "--workspace", str(workspace)]
    return runner.invoke(app, argv)


def test_the_session_start_reads_the_prompt_file_once_and_deletes_it_before_the_agent_starts(
    workspace: Path, orca: _Orca, started: _Start, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: stored")
    content_hash = _launch_tab(workspace, tmp_path)
    path = _handoff(workspace, PROMPT)
    existed_at_start: list[bool] = []
    original = started.__call__

    def watch(program: str, args: Sequence[str], **kwargs: object) -> int:
        existed_at_start.append(path.exists())
        return original(program, args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(claude_launch, "start", watch)

    first = _tab_side(workspace, content_hash, "conv", "--prompt-file", str(path))

    assert first.exit_code == 0, first.output
    assert existed_at_start == [False]
    ((_, args, _, _),) = started.calls
    assert args == ["--model", "opus", "--resume", "conv", PROMPT]
    assert not path.exists()

    second = _tab_side(workspace, content_hash, "conv", "--prompt-file", str(path))

    assert second.exit_code == 1
    assert "prompt file is missing or cannot be read" in second.output
    assert len(started.calls) == 1


def test_an_unreadable_prompt_file_starts_nothing(
    workspace: Path, orca: _Orca, started: _Start, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    content_hash = _launch_tab(workspace, tmp_path)
    path = _handoff(workspace, "x")
    path.write_bytes(b"\xff\xfe")

    result = _tab_side(workspace, content_hash, "conv", "--prompt-file", str(path))

    assert result.exit_code == 1
    assert "prompt file is missing or cannot be read" in result.output
    assert started.calls == []


def test_a_file_outside_the_prompts_folder_is_not_read_or_deleted(
    workspace: Path, orca: _Orca, started: _Start, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    content_hash = _launch_tab(workspace, tmp_path)
    stray = tmp_path / "stray.txt"
    stray.write_text("keep", encoding="utf-8")

    result = _tab_side(workspace, content_hash, "conv", "--prompt-file", str(stray))

    assert result.exit_code == 1
    assert stray.read_text(encoding="utf-8") == "keep"
    assert started.calls == []


def test_a_missing_snapshot_still_consumes_the_prompt_file_and_starts_nothing(
    workspace: Path, orca: _Orca, started: _Start
) -> None:
    path = _handoff(workspace, "x")

    result = _tab_side(workspace, "a" * 64, "conv", "--prompt-file", str(path))

    assert result.exit_code == 1
    assert not path.exists()
    assert started.calls == []


@pytest.mark.parametrize("extra", [["--prompt", "p"], ["--dry-run"], ["--json"], ["--worktree", "."], ["--focus"]])
def test_a_prompt_file_takes_no_prompt_dry_run_json_or_worktree(
    workspace: Path, orca: _Orca, started: _Start, extra: list[str]
) -> None:
    path = _handoff(workspace, "x")

    result = _tab_side(workspace, "a" * 64, "conv", "--prompt-file", str(path), *extra)

    assert result.exit_code == 2
    assert path.exists()
    assert started.calls == []


def test_a_prompt_file_needs_a_conversation(workspace: Path, orca: _Orca, started: _Start) -> None:
    path = _handoff(workspace, "x")

    result = _tab_side(workspace, "a" * 64, "--prompt-file", str(path))

    assert result.exit_code == 2
    assert "--prompt-file needs a conversation" in result.output


def test_the_session_start_still_needs_a_terminal(
    workspace: Path, orca: _Orca, started: _Start, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    content_hash = _launch_tab(workspace, tmp_path)
    path = _handoff(workspace, "x")
    monkeypatch.setattr(launching, "sys", SimpleNamespace(stdin=_Pipe(), stdout=_Terminal()))

    result = _tab_side(workspace, content_hash, "conv", "--prompt-file", str(path))

    assert result.exit_code == 1
    assert "--worktree" in result.output
    assert path.exists()
    assert started.calls == []
