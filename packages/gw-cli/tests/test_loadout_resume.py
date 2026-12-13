"""`gw loadout resume` as a process: on a pseudo-terminal, in front of stand-in agents that record their start."""

from __future__ import annotations

import json
import os
from pathlib import Path

import helpers
import pytest
from gw_kernel.workspace.layout import layout_for
from pty_run import PtyRun, clean_environment, install_stand_ins, run_on_pty

pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs a pseudo-terminal")

SECRET = "s3cr3t-value-7f3a"


def _loadout(workspace: Path, name: str, *lines: str, agent: str = "claude") -> None:
    folder = workspace / "loadouts"
    folder.mkdir(exist_ok=True)
    front = "".join(f"{line}\n" for line in lines)
    (folder / f"{name}.md").write_text(f"---\nagent: {agent}\n{front}---\n", encoding="utf-8", newline="\n")


class _Session:
    """Runs `gw loadout <verb>` on a pty and reads what the stand-in agent recorded."""

    def __init__(self, workspace: Path, tmp_path: Path) -> None:
        self.workspace = workspace
        self.tmp_path = tmp_path
        self.folder = tmp_path / "folder"
        self.folder.mkdir(exist_ok=True)
        self.bin = install_stand_ins(tmp_path / "bin", "claude", "codex")
        self.record = tmp_path / "record.json"

    def gw(self, *args: str, extra_env: dict[str, str] | None = None) -> tuple[PtyRun, dict[str, object] | None]:
        self.record.unlink(missing_ok=True)
        env = clean_environment([self.bin], {"STAND_IN_RECORD": str(self.record), **(extra_env or {})})
        argv = [str(helpers.console_script("gw")), "loadout", *args, "--workspace", str(self.workspace)]
        run = run_on_pty(argv, cwd=self.folder, env=env)
        return run, json.loads(self.record.read_text(encoding="utf-8")) if self.record.exists() else None

    def launch(self, name: str = "reviewer") -> tuple[str, dict[str, object]]:
        run, record = self.gw("launch", name)
        assert run.returncode == 0, run
        assert record is not None
        lines = [line for line in run.stderr.splitlines() if line.startswith("gw loadout resume ")]
        assert len(lines) == 1, run.stderr
        return lines[0].removeprefix("gw loadout resume "), record

    def snapshots(self) -> list[Path]:
        folder = layout_for(self.workspace).cache_dir / "loadouts"
        return sorted(folder.glob("*.json")) if folder.exists() else []

    def cache_files(self) -> list[Path]:
        cache = layout_for(self.workspace).cache_dir / "loadouts"
        return sorted(p for p in cache.rglob("*") if p.is_file()) if cache.exists() else []


@pytest.fixture
def session(workspace: Path, tmp_path: Path) -> _Session:
    return _Session(workspace, tmp_path)


def _args(record: dict[str, object] | None) -> list[str]:
    assert record is not None
    args = record["args"]
    assert isinstance(args, list)
    return args


def test_a_name_resumes_the_latest_launch_after_the_loadout_file_changed(workspace: Path, session: _Session) -> None:
    _loadout(workspace, "reviewer", "model: old", "initial_prompt: first")
    session.launch()
    (first,) = session.snapshots()
    os.utime(first, (1_000_000, 1_000_000))
    _loadout(workspace, "reviewer", "model: new", "initial_prompt: second")
    session.launch()
    _loadout(workspace, "reviewer", "model: edited-after")

    run, record = session.gw("resume", "reviewer", "abc-123")

    assert run.returncode == 0, run
    assert _args(record) == ["--model", "new", "--resume", "abc-123"]
    assert "using launch snapshot " in run.stderr
    assert ", saved " in run.stderr
    assert "gw loadout resume" not in run.stderr


def test_a_hash_and_the_start_of_one_pick_that_snapshot(workspace: Path, session: _Session) -> None:
    _loadout(workspace, "reviewer", "model: old", "env:", f"  API_TOKEN: {SECRET}")
    old_prefix, _ = session.launch()
    (first,) = session.snapshots()
    os.utime(first, (1_000_000, 1_000_000))
    _loadout(workspace, "reviewer", "model: new")
    session.launch()

    by_start, start_record = session.gw("resume", old_prefix)
    by_hash, hash_record = session.gw("resume", first.stem, "conv")

    assert by_start.returncode == by_hash.returncode == 0
    assert _args(start_record)[:2] == ["--model", "old"]
    assert start_record is not None
    assert start_record["settings"] == {"env": {"API_TOKEN": SECRET}}
    hash_args = _args(hash_record)
    assert hash_args[hash_args.index("--resume") + 1] == "conv"
    assert SECRET not in by_start.stderr + by_start.terminal_output


def test_without_a_conversation_the_agents_own_picker_opens_and_with_one_it_goes_straight_to_it(
    workspace: Path, session: _Session
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: go")
    _loadout(workspace, "coder", "model: gpt", "initial_prompt: go", agent="codex")

    _, picker = session.gw("resume", "reviewer")
    _, direct = session.gw("resume", "reviewer", "abc")
    _, codex_picker = session.gw("resume", "coder")
    _, codex_direct = session.gw("resume", "coder", "abc", "--prompt", "more")

    assert _args(picker) == ["--model", "opus", "--resume"]
    assert _args(direct) == ["--model", "opus", "--resume", "abc"]
    assert _args(codex_picker) == ["resume", "--model", "gpt"]
    assert _args(codex_direct) == ["resume", "--model", "gpt", "abc", "more"]


def test_the_prompt_is_the_next_message_and_is_refused_without_a_conversation(
    workspace: Path, session: _Session
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "initial_prompt: go")

    sent, record = session.gw("resume", "reviewer", "abc", "--prompt", "and then")
    refused, nothing = session.gw("resume", "reviewer", "--prompt", "and then")

    assert sent.returncode == 0
    assert _args(record) == ["--model", "opus", "--resume", "abc", "and then"]
    assert refused.returncode == 2
    assert "--prompt needs a conversation" in refused.stderr
    assert nothing is None


def test_model_and_effort_are_not_accepted(workspace: Path, session: _Session) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    for option in ("--model", "--effort"):
        run, record = session.gw("resume", "reviewer", option, "x")
        assert run.returncode == 2
        assert record is None


def test_an_ambiguous_start_is_refused_and_the_matches_are_listed(workspace: Path, session: _Session) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    session.launch()
    (path,) = session.snapshots()
    twin = path.stem[:12] + "0" * 52
    (path.parent / f"{twin}.json").write_text(
        path.read_text(encoding="utf-8").replace(path.stem, twin), encoding="utf-8"
    )

    run, record = session.gw("resume", path.stem[:10])

    assert run.returncode != 0
    assert record is None
    assert path.stem in run.stderr
    assert twin in run.stderr


def test_a_name_with_no_snapshot_resolves_the_file_writes_a_snapshot_and_warns_but_a_hash_is_refused(
    workspace: Path, session: _Session
) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    refused, none = session.gw("resume", "f" * 64)
    assert refused.returncode != 0
    assert none is None
    assert session.cache_files() == []

    run, record = session.gw("resume", "reviewer", "abc")

    assert run.returncode == 0, run
    assert _args(record) == ["--model", "opus", "--resume", "abc"]
    assert "warning: no launch snapshot of loadout 'reviewer'" in run.stderr
    assert len(session.cache_files()) == 1


def test_the_terminal_check_missing_program_and_exit_code_behave_as_for_launch(
    workspace: Path, session: _Session, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    session.launch()

    _, exited = session.gw("resume", "reviewer", extra_env={"STAND_IN_EXIT": "6"})
    run, _ = session.gw("resume", "reviewer", extra_env={"STAND_IN_EXIT": "6"})
    empty = tmp_path / "empty"
    empty.mkdir()
    env = clean_environment([empty], {})
    missing = run_on_pty(
        [str(helpers.console_script("gw")), "loadout", "resume", "reviewer", "--workspace", str(workspace)],
        cwd=session.folder,
        env=env,
    )

    assert exited is not None
    assert run.returncode == 6
    assert missing.returncode == 127
    assert missing.stderr.strip().endswith("Error: no `claude` found on PATH")


def test_the_command_launch_prints_resumes_the_same_session(workspace: Path, session: _Session) -> None:
    (workspace / "loadouts").mkdir()
    (workspace / "loadouts" / "plug").mkdir()
    _loadout(
        workspace,
        "reviewer",
        "model: opus",
        "plugins: [./plug]",
        "output_style: terse",
        "initial_prompt: go",
        "env:",
        f"  API_TOKEN: {SECRET}",
    )
    printed, launched = session.launch()
    _loadout(workspace, "reviewer", "model: changed-since")

    run, resumed = session.gw("resume", printed)

    assert run.returncode == 0, run
    assert len(printed) >= 8
    assert resumed is not None
    assert resumed["settings"] == launched["settings"]
    assert resumed["settings_path"] == launched["settings_path"]
    launched_args = _args(launched)
    plugin = launched_args[launched_args.index("--plugin-dir") + 1]
    resumed_args = _args(resumed)
    assert resumed_args[resumed_args.index("--plugin-dir") + 1] == plugin
    assert resumed_args[:2] == ["--model", "opus"]
    assert resumed_args.index("--resume") < resumed_args.index("--plugin-dir")
    assert "go" not in resumed_args


def test_dry_run_with_no_snapshot_writes_nothing(workspace: Path, session: _Session) -> None:
    _loadout(workspace, "reviewer", "model: opus", "env:", f"  API_TOKEN: {SECRET}")
    before = sorted(workspace.rglob("*"))

    run, record = session.gw("resume", "reviewer", "--dry-run")

    assert run.returncode == 0, run
    assert record is None
    assert session.cache_files() == []
    assert sorted(workspace.rglob("*")) == before
    assert SECRET not in run.stderr + run.terminal_output
