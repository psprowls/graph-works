"""`gw loadout resume --worktree` as a process: a stand-in `orca` records the tab it is asked for, and the recorded
command is then run on a pseudo-terminal against stand-in agents."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import helpers
import pytest
from gw_kernel.workspace.layout import layout_for
from orca_stand_in import install_orca, option_value, recorded_argv
from pty_run import PtyRun, clean_environment, install_stand_ins, run_on_pty

pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs a pseudo-terminal and POSIX shell quoting")

SECRET = "s3cr3t-value-7f3a"
PROMPT = 'line one\nsays "hi" and it\'s $HOME `date`\n\nlast line'
GW_BIN = helpers.console_script("gw").parent


def _loadout(workspace: Path, name: str, *lines: str, agent: str = "claude") -> None:
    folder = workspace / "loadouts"
    folder.mkdir(exist_ok=True)
    front = "".join(f"{line}\n" for line in lines)
    (folder / f"{name}.md").write_text(f"---\nagent: {agent}\n{front}---\n", encoding="utf-8", newline="\n")


class _Tab:
    """Runs `gw loadout resume --worktree ...` with a stand-in `orca`, then the command it was given."""

    def __init__(self, workspace: Path, tmp_path: Path) -> None:
        self.workspace = workspace
        self.tmp_path = tmp_path
        self.folder = tmp_path / "folder"
        self.folder.mkdir(exist_ok=True)
        self.orca_record = tmp_path / "orca.json"

    def resume(
        self, *args: str, orca_error: str | None = None, name: str = "reviewer"
    ) -> subprocess.CompletedProcess[str]:
        self.orca_record.unlink(missing_ok=True)
        extra = {"STAND_IN_ORCA_RECORD": str(self.orca_record)}
        if orca_error:
            extra["STAND_IN_ORCA_ERROR"] = orca_error
        env = clean_environment([install_orca(self.tmp_path / "orca-bin"), GW_BIN], extra)
        argv = [str(helpers.console_script("gw")), "loadout", "resume", name, *args]
        argv += ["--worktree", str(self.folder), "--workspace", str(self.workspace)]
        return subprocess.run(
            argv, cwd=self.tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
        )

    @property
    def argv(self) -> list[str]:
        return recorded_argv(self.orca_record)

    @property
    def command(self) -> str:
        return option_value(self.argv, "--command")

    def run_command(self) -> tuple[PtyRun, dict[str, object] | None]:
        stand_ins = install_stand_ins(self.tmp_path / "agents", "claude", "codex")
        record = self.tmp_path / "tab.json"
        record.unlink(missing_ok=True)
        env = clean_environment([stand_ins, GW_BIN], {"STAND_IN_RECORD": str(record), "STAND_IN_KEYS": "TOKEN"})
        run = run_on_pty(["/bin/sh", "-c", self.command], cwd=self.folder, env=env)
        return run, json.loads(record.read_text(encoding="utf-8")) if record.exists() else None

    def launch_once(self) -> str:
        """Launch `reviewer` in a tab (writes its snapshot); the snapshot's hash."""
        env = clean_environment(
            [install_orca(self.tmp_path / "orca-bin"), GW_BIN], {"STAND_IN_ORCA_RECORD": str(self.tmp_path / "x.json")}
        )
        argv = [str(helpers.console_script("gw")), "loadout", "launch", "reviewer", "--worktree", str(self.folder)]
        done = subprocess.run(
            [*argv, "--workspace", str(self.workspace)],
            cwd=self.tmp_path,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done
        (snapshot,) = self.snapshots()
        return snapshot.stem

    def snapshots(self) -> list[Path]:
        folder = layout_for(self.workspace).cache_dir / "loadouts"
        return sorted(folder.glob("*.json")) if folder.exists() else []

    def prompt_files(self) -> list[Path]:
        folder = layout_for(self.workspace).cache_dir / "loadouts" / "prompts"
        return sorted(folder.glob("*")) if folder.exists() else []


@pytest.fixture
def tab(workspace: Path, tmp_path: Path) -> _Tab:
    env = ["env:", f"  TOKEN: {SECRET}"]
    _loadout(workspace, "reviewer", "model: opus", "effort: high", "initial_prompt: stored", *env)
    return _Tab(workspace, tmp_path)


def test_the_tab_resumes_the_snapshot_without_a_conversation(tab: _Tab) -> None:
    content_hash = tab.launch_once()

    done = tab.resume()
    run, record = tab.run_command()

    assert done.returncode == 0, done
    assert content_hash in tab.command
    assert str(tab.workspace.resolve()) in tab.command
    assert run.returncode == 0, run
    assert record is not None
    assert record["args"][:5] == ["--model", "opus", "--effort", "high", "--resume"]  # type: ignore[index]
    assert "--settings" in record["args"]  # type: ignore[operator]
    assert "stored" not in record["args"]  # type: ignore[operator]
    assert record["settings"] == {"env": {"TOKEN": SECRET}}
    assert record["tty"] == [True, True]
    assert tab.prompt_files() == []


def test_a_conversation_with_a_space_in_it_reaches_the_agent_whole(tab: _Tab) -> None:
    tab.launch_once()

    done = tab.resume("my conversation 1")
    run, record = tab.run_command()

    assert done.returncode == 0, done
    assert run.returncode == 0, run
    assert record is not None
    args = record["args"]
    assert isinstance(args, list)
    assert args[args.index("--resume") + 1] == "my conversation 1"


def test_a_prompt_with_lines_and_quotes_is_in_no_command_and_arrives_intact_and_its_file_is_gone(tab: _Tab) -> None:
    tab.launch_once()

    done = tab.resume("conv", "--prompt", PROMPT)

    assert done.returncode == 0, done
    for text in (tab.command, " ".join(tab.argv), done.stdout, done.stderr):
        assert "line one" not in text
        assert "last line" not in text
        assert "says" not in text
    (file,) = tab.prompt_files()
    assert str(file) in tab.command
    assert stat.S_IMODE(file.stat().st_mode) == 0o600

    run, record = tab.run_command()

    assert run.returncode == 0, run
    assert record is not None
    args = record["args"]
    assert isinstance(args, list)
    assert args[args.index("--resume") + 1] == "conv"
    assert args[-1] == PROMPT
    assert not file.exists()
    assert tab.prompt_files() == []


def test_a_second_run_of_the_same_command_is_refused_and_the_agent_is_not_started(tab: _Tab) -> None:
    tab.launch_once()
    assert tab.resume("conv", "--prompt", PROMPT).returncode == 0
    first, record = tab.run_command()
    assert first.returncode == 0, first
    assert record is not None

    second, again = tab.run_command()

    assert second.returncode != 0
    assert "prompt file is missing or cannot be read" in second.stderr
    assert again is None


def test_a_prompt_file_that_cannot_be_read_starts_nothing(tab: _Tab) -> None:
    tab.launch_once()
    assert tab.resume("conv", "--prompt", PROMPT).returncode == 0
    (file,) = tab.prompt_files()
    file.write_bytes(b"\xff\xfe\x00")

    run, record = tab.run_command()

    assert run.returncode != 0
    assert "prompt file is missing or cannot be read" in run.stderr
    assert record is None


def test_an_orca_failure_says_so_and_leaves_no_prompt_file(tab: _Tab) -> None:
    tab.launch_once()

    done = tab.resume("conv", "--prompt", PROMPT, orca_error="runtime_unavailable")

    assert done.returncode != 0
    assert "Orca is not running" in done.stderr
    assert tab.prompt_files() == []


def test_a_name_with_no_snapshot_resolves_writes_and_warns_then_opens_the_tab_on_it(tab: _Tab) -> None:
    assert tab.snapshots() == []

    done = tab.resume("conv")

    assert done.returncode == 0, done
    assert "no launch snapshot of loadout 'reviewer'" in done.stderr
    (snapshot,) = tab.snapshots()
    assert snapshot.stem in tab.command
    run, record = tab.run_command()
    assert run.returncode == 0, run
    assert record is not None
    args = record["args"]
    assert isinstance(args, list)
    assert args[args.index("--resume") + 1] == "conv"


def test_a_hash_with_no_snapshot_opens_no_tab(tab: _Tab) -> None:
    done = tab.resume("conv", name="a" * 64)

    assert done.returncode != 0
    assert not tab.orca_record.exists()
    assert tab.snapshots() == []


def test_focus_the_title_and_json_are_as_for_launch(tab: _Tab) -> None:
    _loadout(tab.workspace, "reviewer", "label: Code reviewer", "model: opus")
    tab.launch_once()

    done = tab.resume("conv", "--focus", "--json")

    assert done.returncode == 0, done
    assert "--focus" in tab.argv
    assert option_value(tab.argv, "--title") == "Code reviewer"
    assert json.loads(done.stdout)["handle"] == "term_stand_in"


def test_dry_run_writes_no_prompt_file_and_opens_no_tab(tab: _Tab) -> None:
    tab.launch_once()
    before = sorted(tab.workspace.rglob("*"))

    done = tab.resume("conv", "--prompt", PROMPT, "--dry-run", "--json")

    assert done.returncode == 0, done
    assert json.loads(done.stdout)["folder"] == str(tab.folder.resolve())
    assert not tab.orca_record.exists()
    assert tab.prompt_files() == []
    assert sorted(tab.workspace.rglob("*")) == before
