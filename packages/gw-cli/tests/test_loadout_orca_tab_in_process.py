"""`gw loadout launch --worktree` and `--snapshot` in this process: the Orca port and the agent start are recorders.

The process suite (`test_loadout_launch_worktree.py`) proves the real tab command; its subprocesses are not
measured by coverage, so these tests walk every branch in process.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from gw_cli import claude_launch
from gw_cli.cli import app
from gw_cli.loadout_cli import launching, orca_tab
from gw_kernel.workspace.layout import layout_for
from typer.testing import CliRunner, Result
from workflow_orca import OrcaCliError, OrcaCliPort

runner = CliRunner()


class _Terminal:
    def isatty(self) -> bool:
        return True


def _loadout(workspace: Path, name: str, *lines: str, agent: str = "claude") -> None:
    folder = workspace / "loadouts"
    folder.mkdir(exist_ok=True)
    front = "".join(f"{line}\n" for line in lines)
    (folder / f"{name}.md").write_text(f"---\nagent: {agent}\n{front}---\n", encoding="utf-8", newline="\n")


class _Orca:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.raises: Exception | None = None

    def terminal_create(self, folder: str, *, command: str, title: str, focus: bool = False) -> str:
        self.calls.append((folder, {"command": command, "title": title, "focus": focus}))
        if self.raises is not None:
            raise self.raises
        return "term_7"


@pytest.fixture
def orca(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Orca:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("orca", "claude"):
        (bin_dir / name).write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    recorder = _Orca()
    monkeypatch.setattr(OrcaCliPort, "terminal_create", lambda self, *a, **k: recorder.terminal_create(*a, **k))
    return recorder


def _tab(workspace: Path, folder: Path, *args: str) -> Result:
    argv = ["loadout", "launch", "reviewer", "--worktree", str(folder), *args, "--workspace", str(workspace)]
    return runner.invoke(app, argv)


def test_a_tab_is_opened_for_the_snapshot_and_text_mode_prints_the_handle_and_the_warnings(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "output_style: A", "settings:", "  outputStyle: B")

    result = _tab(workspace, tmp_path)

    assert result.exit_code == 0, result.output
    assert f"opened terminal term_7 in {tmp_path.resolve()}" in result.stdout
    assert "warning: settings key outputStyle is set by the overlay" in result.output
    ((folder, call),) = orca.calls
    assert folder == str(tmp_path.resolve())
    assert call["title"] == "reviewer"
    assert call["focus"] is False
    assert "--snapshot" in str(call["command"])


def test_json_mode_projects_the_tab_with_its_warnings(workspace: Path, orca: _Orca, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "output_style: A", "settings:", "  outputStyle: B")

    result = _tab(workspace, tmp_path, "--json", "--focus")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["handle"] == "term_7"
    assert payload["warnings"]
    assert orca.calls[0][1]["focus"] is True


def test_a_loadout_with_errors_opens_no_tab(workspace: Path, orca: _Orca, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: [a]")

    result = _tab(workspace, tmp_path)

    assert result.exit_code == 1
    assert orca.calls == []


def test_a_loadout_for_another_agent_opens_no_tab(workspace: Path, orca: _Orca, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", agent="gemini")

    result = _tab(workspace, tmp_path)

    assert result.exit_code != 0
    assert orca.calls == []


@pytest.mark.parametrize(
    ("raises", "expected"),
    [
        (FileNotFoundError(2, "no such file"), "Orca is not installed"),
        (OrcaCliError(["orca"], returncode=1, stderr="", code="runtime_unavailable"), "Orca is not running"),
        (OrcaCliError(["orca"], returncode=1, stderr="", code="selector_not_found"), "does not know the folder"),
        (OrcaCliError(["orca"], returncode=1, stderr="boom", code="other"), "Orca could not open the terminal"),
    ],
)
def test_orca_failures_are_mapped_to_their_own_message(
    workspace: Path, orca: _Orca, tmp_path: Path, raises: Exception, expected: str
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    orca.raises = raises

    result = _tab(workspace, tmp_path)

    assert result.exit_code == 1
    assert expected in result.output


def test_the_title_is_the_label_when_there_is_one(workspace: Path, orca: _Orca, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "label: Pretty")
    assert _tab(workspace, tmp_path).exit_code == 0
    assert orca.calls[0][1]["title"] == "Pretty"


def test_the_command_quotes_a_workspace_with_a_space() -> None:
    assert orca_tab.tab_command(["gw", "--workspace", "/a b"]) == "gw --workspace '/a b'"


# --- --snapshot ---------------------------------------------------------------------


class _Start:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, program: str, args: object, **_: object) -> int:
        self.calls.append(list(args))  # type: ignore[call-overload]
        return 0


@pytest.fixture
def started(orca: _Orca, monkeypatch: pytest.MonkeyPatch) -> _Start:
    monkeypatch.setattr(launching, "sys", SimpleNamespace(stdin=_Terminal(), stdout=_Terminal()))
    recorder = _Start()
    monkeypatch.setattr(claude_launch, "start", recorder)
    return recorder


def _snapshot_hash(workspace: Path) -> str:
    (snapshot,) = (p for p in (layout_for(workspace).cache_dir / "loadouts").glob("*.json"))
    return snapshot.stem


def _from_snapshot(workspace: Path, content_hash: str, *args: str, name: str = "reviewer") -> Result:
    argv = ["loadout", "launch", name, "--snapshot", content_hash, *args, "--workspace", str(workspace)]
    return runner.invoke(app, argv)


def test_a_snapshot_starts_the_session_it_holds_with_the_overrides_it_was_written_with(
    workspace: Path, orca: _Orca, started: _Start, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: go")
    assert _tab(workspace, tmp_path, "--model", "sonnet").exit_code == 0

    result = _from_snapshot(workspace, _snapshot_hash(workspace))

    assert result.exit_code == 0, result.output
    assert started.calls == [["--model", "sonnet", "go"]]


def test_a_missing_snapshot_starts_nothing_and_does_not_read_the_loadout_file(
    workspace: Path, orca: _Orca, started: _Start
) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = _from_snapshot(workspace, "0" * 64)

    assert result.exit_code == 1
    assert "no launch snapshot" in result.output
    assert started.calls == []
    assert not (layout_for(workspace).cache_dir / "loadouts").exists()


def test_a_snapshot_of_another_loadout_starts_nothing(
    workspace: Path, orca: _Orca, started: _Start, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    assert _tab(workspace, tmp_path).exit_code == 0

    result = _from_snapshot(workspace, _snapshot_hash(workspace), name="other")

    assert result.exit_code == 1
    assert "is of loadout 'reviewer'" in result.output
    assert started.calls == []


@pytest.mark.parametrize("extra", [["--model", "m"], ["--prompt", ""], ["--dry-run"], ["--json"], ["--worktree", "."]])
def test_a_snapshot_takes_no_other_option(workspace: Path, orca: _Orca, started: _Start, extra: list[str]) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = _from_snapshot(workspace, "0" * 64, *extra)

    assert result.exit_code == 2
    assert started.calls == []


def test_focus_without_worktree_is_a_usage_error(workspace: Path, orca: _Orca) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = runner.invoke(app, ["loadout", "launch", "reviewer", "--focus", "--workspace", str(workspace)])

    assert result.exit_code == 2
    assert "--focus needs --worktree" in result.output


def test_a_folder_that_is_missing_or_a_file_is_refused_and_nothing_is_written(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    a_file = tmp_path / "file"
    a_file.write_text("x", encoding="utf-8")

    missing = _tab(workspace, tmp_path / "nope")
    not_a_folder = _tab(workspace, a_file)

    assert missing.exit_code == 1
    assert "does not exist" in missing.output
    assert not_a_folder.exit_code == 1
    assert "is not a folder" in not_a_folder.output
    assert orca.calls == []
    assert not (layout_for(workspace).cache_dir / "loadouts").exists()


def test_no_orca_on_path_is_refused_before_the_snapshot_is_written(
    workspace: Path, orca: _Orca, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))

    result = _tab(workspace, tmp_path)

    assert result.exit_code == 1
    assert "Orca is not installed" in result.output
    assert not (layout_for(workspace).cache_dir / "loadouts").exists()


def test_dry_run_with_a_worktree_shows_the_folder_and_opens_no_tab(
    workspace: Path, orca: _Orca, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = _tab(workspace, tmp_path, "--dry-run", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["folder"] == str(tmp_path.resolve())
    assert orca.calls == []
