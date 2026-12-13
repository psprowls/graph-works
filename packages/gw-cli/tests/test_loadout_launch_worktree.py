"""`gw loadout launch --worktree` as a process: a stand-in `orca` records the tab it is asked for, and the
recorded command is then run on a pseudo-terminal against stand-in agents and compared with a direct launch."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import helpers
import pytest
from gw_kernel.workspace.layout import layout_for
from orca_stand_in import install_orca, option_value, recorded_argv
from pty_run import PtyRun, clean_environment, install_stand_ins, run_on_pty

pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs a pseudo-terminal and POSIX shell quoting")

SECRET = "s3cr3t-value-7f3a"
PROMPT = "prompt-marker-4411"
GW_BIN = helpers.console_script("gw").parent


def _loadout(workspace: Path, name: str, *lines: str, agent: str = "claude") -> None:
    folder = workspace / "loadouts"
    folder.mkdir(exist_ok=True)
    front = "".join(f"{line}\n" for line in lines)
    (folder / f"{name}.md").write_text(f"---\nagent: {agent}\n{front}---\n", encoding="utf-8", newline="\n")


class Opened:
    """The result of `gw loadout launch --worktree ...` with a stand-in `orca`."""

    def __init__(self, completed: subprocess.CompletedProcess[str], record: Path) -> None:
        self.completed = completed
        self.record = record

    @property
    def argv(self) -> list[str]:
        return recorded_argv(self.record)

    @property
    def command(self) -> str:
        return option_value(self.argv, "--command")

    def payload(self) -> dict[str, object]:
        data = json.loads(self.completed.stdout)
        assert isinstance(data, dict)
        return data


def _open(
    workspace: Path,
    tmp_path: Path,
    *args: str,
    name: str = "reviewer",
    folder: Path | None = None,
    with_orca: bool = True,
    orca_error: str | None = None,
) -> Opened:
    target = folder or tmp_path / "folder"
    target.mkdir(exist_ok=True)
    record = tmp_path / "orca.json"
    record.unlink(missing_ok=True)
    path_dirs = [GW_BIN]
    if with_orca:
        path_dirs.insert(0, install_orca(tmp_path / "orca-bin"))
    extra = {"STAND_IN_ORCA_RECORD": str(record)}
    if orca_error:
        extra["STAND_IN_ORCA_ERROR"] = orca_error
    argv = [str(helpers.console_script("gw")), "loadout", "launch", name, *args, "--workspace", str(workspace)]
    completed = subprocess.run(
        argv,
        cwd=tmp_path,
        env=clean_environment(path_dirs, extra),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    return Opened(completed, record)


def _run_command(command: str, folder: Path, tmp_path: Path, record: Path) -> tuple[PtyRun, dict[str, object] | None]:
    stand_ins = install_stand_ins(tmp_path / "agents", "claude", "codex")
    record.unlink(missing_ok=True)
    env = clean_environment([stand_ins, GW_BIN], {"STAND_IN_RECORD": str(record), "STAND_IN_KEYS": "TOKEN"})
    run = run_on_pty(["/bin/sh", "-c", command], cwd=folder, env=env)
    return run, json.loads(record.read_text(encoding="utf-8")) if record.exists() else None


def _direct(workspace: Path, tmp_path: Path, folder: Path, *args: str) -> dict[str, object]:
    stand_ins = install_stand_ins(tmp_path / "agents", "claude", "codex")
    record = tmp_path / "direct.json"
    record.unlink(missing_ok=True)
    env = clean_environment([stand_ins], {"STAND_IN_RECORD": str(record), "STAND_IN_KEYS": "TOKEN"})
    argv = [str(helpers.console_script("gw")), "loadout", "launch", "reviewer", *args, "--workspace", str(workspace)]
    run = run_on_pty(argv, cwd=folder, env=env)
    assert run.returncode == 0, run
    return json.loads(record.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _cache_files(workspace: Path) -> list[Path]:
    cache = layout_for(workspace).cache_dir / "loadouts"
    return sorted(p for p in cache.rglob("*") if p.is_file()) if cache.exists() else []


def test_the_tab_opens_in_the_background_with_the_folder_the_title_and_a_command_and_the_handle_is_printed(
    workspace: Path, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "label: Code reviewer", "model: opus")

    opened = _open(workspace, tmp_path, "--worktree", str(tmp_path / "folder"), "--json")

    assert opened.completed.returncode == 0, opened.completed
    argv = opened.argv
    assert argv[:2] == ["terminal", "create"]
    assert option_value(argv, "--worktree") == f"path:{(tmp_path / 'folder').resolve()}"
    assert option_value(argv, "--title") == "Code reviewer"
    assert "--focus" not in argv
    payload = opened.payload()
    assert payload["handle"] == "term_stand_in"
    assert payload["title"] == "Code reviewer"
    assert payload["folder"] == str((tmp_path / "folder").resolve())


def test_the_title_is_the_loadouts_name_when_it_has_no_label_and_focus_switches_to_the_tab(
    workspace: Path, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    opened = _open(workspace, tmp_path, "--worktree", str(tmp_path / "folder"), "--focus")

    assert opened.completed.returncode == 0, opened.completed
    assert option_value(opened.argv, "--title") == "reviewer"
    assert "--focus" in opened.argv
    assert "term_stand_in" in opened.completed.stdout


def test_the_command_names_the_workspace_and_the_full_hash_and_holds_no_prompt_or_env_value(
    workspace: Path, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: stored", "env:", f"  TOKEN: {SECRET}")

    opened = _open(workspace, tmp_path, "--worktree", str(tmp_path / "folder"), "--prompt", PROMPT)

    assert opened.completed.returncode == 0, opened.completed
    command = opened.command
    assert str(workspace.resolve()) in command
    ((snapshot,),) = [(p,) for p in _cache_files(workspace) if re.fullmatch(r"[0-9a-f]{64}", p.stem)]
    assert snapshot.stem in command
    for hidden in (SECRET, PROMPT, "stored", "TOKEN"):
        assert hidden not in command
        assert hidden not in opened.completed.stdout
        assert hidden not in opened.completed.stderr


def test_the_tabs_command_starts_the_session_that_was_asked_for_overrides_included(
    workspace: Path, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "effort: high", "initial_prompt: go", "env:", f"  TOKEN: {SECRET}")
    folder = tmp_path / "folder"
    overrides = ["--model", "sonnet", "--prompt", "other"]

    opened = _open(workspace, tmp_path, "--worktree", str(folder), *overrides)
    run, record = _run_command(opened.command, folder, tmp_path, tmp_path / "tab.json")
    direct = _direct(workspace, tmp_path, folder, *overrides)

    assert run.returncode == 0, run
    assert record is not None
    assert record["args"] == direct["args"]
    assert record["args"][:4] == ["--model", "sonnet", "--effort", "high"]  # type: ignore[index]
    assert record["args"][-1] == "other"  # type: ignore[index]
    assert record["settings"] == direct["settings"] == {"env": {"TOKEN": SECRET}}
    assert record["settings_path"] == direct["settings_path"]
    assert record["settings_mode"] == direct["settings_mode"] == 0o600
    assert record["tty"] == [True, True]
    assert Path(str(record["cwd"])).resolve() == folder.resolve()


def test_a_codex_session_runs_the_same_way_from_the_tab(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: gpt", "initial_prompt: go", "env:", f"  TOKEN: {SECRET}", agent="codex")
    folder = tmp_path / "folder"

    opened = _open(workspace, tmp_path, "--worktree", str(folder))
    run, record = _run_command(opened.command, folder, tmp_path, tmp_path / "tab.json")
    direct = _direct(workspace, tmp_path, folder)

    assert run.returncode == 0, run
    assert record is not None
    assert record["args"] == direct["args"] == ["--model", "gpt", "go"]
    assert record["env"] == direct["env"] == {"TOKEN": SECRET}


def test_a_workspace_path_with_a_space_works_in_the_tab(tmp_path: Path) -> None:
    workspace = helpers.initialized_workspace(tmp_path / "my works")
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: go")
    folder = tmp_path / "folder"

    opened = _open(workspace, tmp_path, "--worktree", str(folder))
    run, record = _run_command(opened.command, folder, tmp_path, tmp_path / "tab.json")

    assert opened.completed.returncode == 0, opened.completed
    assert "my works" in opened.command
    assert run.returncode == 0, run
    assert record is not None
    assert record["args"] == ["--model", "opus", "go"]


def test_a_missing_snapshot_refuses_and_starts_nothing_and_never_falls_back_to_the_loadout_file(
    workspace: Path, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: go")
    folder = tmp_path / "folder"
    opened = _open(workspace, tmp_path, "--worktree", str(folder), "--prompt", "lost")
    for file in _cache_files(workspace):
        file.unlink()

    run, record = _run_command(opened.command, folder, tmp_path, tmp_path / "tab.json")

    assert run.returncode != 0
    assert "no launch snapshot" in run.stderr
    assert record is None


def test_the_tab_command_still_needs_a_terminal(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    folder = tmp_path / "folder"
    opened = _open(workspace, tmp_path, "--worktree", str(folder))

    completed = subprocess.run(
        ["/bin/sh", "-c", opened.command],
        cwd=folder,
        env=clean_environment([GW_BIN]),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode != 0
    assert "--worktree" in completed.stderr


def test_dot_is_the_current_folder(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    (tmp_path / "folder").mkdir()
    record = tmp_path / "orca.json"
    env = clean_environment([install_orca(tmp_path / "orca-bin"), GW_BIN], {"STAND_IN_ORCA_RECORD": str(record)})
    argv = [str(helpers.console_script("gw")), "loadout", "launch", "reviewer", "--worktree", ".", "--json"]

    completed = subprocess.run(
        [*argv, "--workspace", str(workspace)],
        cwd=tmp_path / "folder",
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed
    assert option_value(recorded_argv(record), "--worktree") == f"path:{(tmp_path / 'folder').resolve()}"


@pytest.mark.parametrize("kind", ["missing", "file"])
def test_a_path_that_is_not_an_existing_folder_is_refused_before_anything_is_written(
    workspace: Path, tmp_path: Path, kind: str
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    target = tmp_path / "nothing-here"
    if kind == "file":
        target.write_text("x", encoding="utf-8")

    opened = _open(workspace, tmp_path, "--worktree", str(target))

    assert opened.completed.returncode != 0
    assert "--worktree" in opened.completed.stderr
    assert _cache_files(workspace) == []
    assert not opened.record.exists()
    assert kind == "file" or not target.exists()


def test_focus_without_worktree_is_a_usage_error(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    opened = _open(workspace, tmp_path, "--focus")

    assert opened.completed.returncode == 2
    assert "--worktree" in opened.completed.stderr
    assert _cache_files(workspace) == []


@pytest.mark.parametrize(
    ("error", "message"),
    [
        ("runtime_unavailable", "Orca is not running"),
        ("selector_not_found", "Orca does not know the folder"),
        ("something_else", "Orca could not open the terminal"),
    ],
)
def test_each_orca_failure_has_its_own_message_and_a_non_zero_exit(
    workspace: Path, tmp_path: Path, error: str, message: str
) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    opened = _open(workspace, tmp_path, "--worktree", str(tmp_path / "folder"), orca_error=error)

    assert opened.completed.returncode != 0
    assert message in opened.completed.stderr


def test_orca_not_installed_is_its_own_message_and_nothing_is_written(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    opened = _open(workspace, tmp_path, "--worktree", str(tmp_path / "folder"), with_orca=False)

    assert opened.completed.returncode != 0
    assert "Orca is not installed" in opened.completed.stderr
    assert _cache_files(workspace) == []


def test_dry_run_with_a_worktree_shows_the_folder_and_needs_no_orca_and_writes_nothing(
    workspace: Path, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "env:", f"  TOKEN: {SECRET}")
    before = sorted(workspace.rglob("*"))

    opened = _open(workspace, tmp_path, "--worktree", str(tmp_path / "folder"), "--dry-run", "--json", with_orca=False)

    assert opened.completed.returncode == 0, opened.completed
    assert opened.payload()["folder"] == str((tmp_path / "folder").resolve())
    assert SECRET not in opened.completed.stdout
    assert not opened.record.exists()
    assert sorted(workspace.rglob("*")) == before


def test_a_launch_without_worktree_needs_no_orca(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    stand_ins = install_stand_ins(tmp_path / "agents", "claude")
    record = tmp_path / "direct.json"
    env = clean_environment([stand_ins], {"STAND_IN_RECORD": str(record)})
    argv = [str(helpers.console_script("gw")), "loadout", "launch", "reviewer", "--workspace", str(workspace)]

    run = run_on_pty(argv, cwd=tmp_path, env=env)

    assert run.returncode == 0, run
    assert json.loads(record.read_text(encoding="utf-8"))["args"] == ["--model", "opus"]
