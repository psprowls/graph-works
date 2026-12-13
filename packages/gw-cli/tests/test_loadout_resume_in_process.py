"""`gw loadout resume` in this process: the process boundary (`claude_launch.start`) is replaced by a recorder.

The pseudo-terminal suite (`test_loadout_resume.py`) proves the real start; its subprocesses are not measured by
coverage, so these tests walk every branch of the verb in process.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest
from gw_cli import claude_launch, exit_codes
from gw_cli.cli import app
from gw_cli.loadout_cli import launching
from gw_kernel.workspace.launch_snapshots import list_launch_snapshots, snapshots_dir
from gw_kernel.workspace.layout import layout_for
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


def _resume(workspace: Path, *args: str) -> Result:
    return runner.invoke(app, ["loadout", "resume", *args, "--workspace", str(workspace)])


def _saved(workspace: Path) -> list[str]:
    return sorted(entry.content_hash for entry in list_launch_snapshots(layout_for(workspace)))


def _age(workspace: Path, content_hash: str, seconds: int) -> None:
    path = snapshots_dir(layout_for(workspace)) / f"{content_hash}.json"
    os.utime(path, (seconds, seconds))


def _two_launches(workspace: Path, agent: _Start) -> tuple[str, str]:
    """Launch `reviewer`, edit it, launch again; the (old, new) hashes. The first is aged so the order is certain."""
    _loadout(workspace, "reviewer", "model: old", "initial_prompt: first")
    assert _launch(workspace).exit_code == 0
    (old,) = _saved(workspace)
    _age(workspace, old, 1_000_000)
    _loadout(workspace, "reviewer", "model: new", "initial_prompt: second")
    assert _launch(workspace).exit_code == 0
    (new,) = set(_saved(workspace)) - {old}
    agent.calls.clear()
    return old, new


def test_a_name_resumes_the_latest_snapshot_and_prints_when_it_was_saved_and_its_hash(
    workspace: Path, agent: _Start
) -> None:
    old, new = _two_launches(workspace, agent)

    result = _resume(workspace, "reviewer")

    assert result.exit_code == 0, result.output
    ((program, args, name, env),) = agent.calls
    assert (Path(program).name, name, env) == ("claude", "claude", None)
    assert args == ["--model", "new", "--resume"]
    assert f"using launch snapshot {new} of reviewer, saved " in result.output
    assert old not in result.output


def test_a_full_hash_and_the_start_of_one_pick_that_snapshot_after_the_loadout_file_changed(
    workspace: Path, agent: _Start
) -> None:
    old, new = _two_launches(workspace, agent)

    full = _resume(workspace, old)
    start = _resume(workspace, new[:8], "abc-123")

    assert full.exit_code == start.exit_code == 0
    assert [args for _, args, _, _ in agent.calls] == [
        ["--model", "old", "--resume"],
        ["--model", "new", "--resume", "abc-123"],
    ]


def test_the_loadouts_own_initial_prompt_is_never_sent(workspace: Path, agent: _Start) -> None:
    _two_launches(workspace, agent)

    assert _resume(workspace, "reviewer", "abc").exit_code == 0

    ((_, args, _, _),) = agent.calls
    assert "second" not in args
    assert args == ["--model", "new", "--resume", "abc"]


def test_a_prompt_is_the_next_message_and_needs_a_conversation(workspace: Path, agent: _Start) -> None:
    _two_launches(workspace, agent)

    refused = _resume(workspace, "reviewer", "--prompt", "next")
    sent = _resume(workspace, "reviewer", "abc", "--prompt", "next")
    dashed = _resume(workspace, "reviewer", "abc", "--prompt=-x")

    assert refused.exit_code == 2
    assert "--prompt needs a conversation" in refused.output
    assert sent.exit_code == dashed.exit_code == 0
    assert [args[2:] for _, args, _, _ in agent.calls] == [
        ["--resume", "abc", "next"],
        ["--resume", "abc", "--", "-x"],
    ]


def test_model_and_effort_are_not_accepted(workspace: Path, agent: _Start) -> None:
    _two_launches(workspace, agent)

    for option in ("--model", "--effort"):
        result = _resume(workspace, "reviewer", option, "x")
        assert result.exit_code == 2
    assert agent.calls == []


def test_a_name_with_no_snapshot_resolves_the_loadout_file_writes_a_snapshot_and_warns(
    workspace: Path, agent: _Start
) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = _resume(workspace, "reviewer", "abc")

    assert result.exit_code == 0, result.output
    assert "warning: no launch snapshot of loadout 'reviewer'; resolved the loadout file" in result.output
    assert len(_saved(workspace)) == 1
    ((_, args, _, _),) = agent.calls
    assert args == ["--model", "opus", "--resume", "abc"]


def test_a_hash_with_no_snapshot_is_refused_and_nothing_starts_or_is_written(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = _resume(workspace, "a" * 64)

    assert result.exit_code == 1
    assert "no loadout or launch snapshot matches" in result.output
    assert agent.calls == []
    assert not (layout_for(workspace).cache_dir / "loadouts").exists()


def test_a_start_shared_by_two_snapshots_is_refused_and_both_are_listed(workspace: Path, agent: _Start) -> None:
    old, _ = _two_launches(workspace, agent)
    folder = snapshots_dir(layout_for(workspace))
    twin = old[:12] + "0" * 52
    data = json.loads((folder / f"{old}.json").read_text(encoding="utf-8"))
    data["content_hash"] = twin
    (folder / f"{twin}.json").write_text(json.dumps(data), encoding="utf-8")

    result = _resume(workspace, old[:10])

    assert result.exit_code == exit_codes.AMBIGUOUS
    assert old in result.output
    assert twin in result.output
    assert agent.calls == []


def test_junk_in_the_cache_is_skipped(workspace: Path, agent: _Start) -> None:
    _two_launches(workspace, agent)
    folder = snapshots_dir(layout_for(workspace))
    (folder / "notes").mkdir(exist_ok=True)
    (folder / "junk.json").write_text("{", encoding="utf-8")
    (folder / f"{'0' * 64}.json").write_text("{", encoding="utf-8")

    assert _resume(workspace, "reviewer").exit_code == 0

    assert agent.calls[0][1] == ["--model", "new", "--resume"]


def test_the_text_names_neither_a_loadout_nor_a_snapshot(workspace: Path, agent: _Start) -> None:
    result = _resume(workspace, "nobody")

    assert result.exit_code == 1
    assert "no loadout or launch snapshot" in result.output
    assert agent.calls == []


def test_a_loadout_with_errors_and_no_snapshot_starts_nothing(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: [a]")

    result = _resume(workspace, "reviewer")

    assert result.exit_code == 1
    assert "cannot launch loadout 'reviewer'" in result.output
    assert agent.calls == []
    assert _saved(workspace) == []


def test_the_private_settings_file_is_the_snapshots_and_survives_the_loadout_file_changing(
    workspace: Path, agent: _Start
) -> None:
    _loadout(workspace, "reviewer", "env:", "  TOKEN: sekrit")
    assert _launch(workspace).exit_code == 0
    (old,) = _saved(workspace)
    _loadout(workspace, "reviewer", "env:", "  TOKEN: other")
    agent.calls.clear()

    result = _resume(workspace, old[:8])

    assert result.exit_code == 0, result.output
    ((_, args, _, _),) = agent.calls
    path = Path(args[args.index("--settings") + 1])
    assert json.loads(path.read_text(encoding="utf-8")) == {"env": {"TOKEN": "sekrit"}}
    assert path.stem == old
    assert "sekrit" not in result.output


def test_a_codex_snapshot_resumes_through_the_subcommand_with_its_env(
    workspace: Path, agent: _Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loadout(workspace, "reviewer", "model: gpt", "initial_prompt: go", "env:", "  TOKEN: sekrit", agent="codex")
    assert _launch(workspace).exit_code == 0
    agent.calls.clear()
    monkeypatch.setenv("KEPT", "yes")

    result = _resume(workspace, "reviewer", "sess", "--prompt", "next")

    assert result.exit_code == 0, result.output
    ((program, args, name, env),) = agent.calls
    assert (Path(program).name, name) == ("codex", "codex")
    assert args == ["resume", "--model", "gpt", "sess", "next"]
    assert env is not None
    assert (env["TOKEN"], env["KEPT"]) == ("sekrit", "yes")
    assert "sekrit" not in result.output


def test_the_terminal_check_the_program_and_the_exit_code_behave_as_for_launch(
    workspace: Path, agent: _Start, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_launches(workspace, agent)
    before = _saved(workspace)

    agent.result = 9
    exited = _resume(workspace, "reviewer")
    agent.result = PermissionError(13, "Permission denied")
    failed = _resume(workspace, "reviewer")
    agent.calls.clear()
    monkeypatch.setattr(launching, "sys", SimpleNamespace(stdin=_Pipe(), stdout=_Terminal()))
    piped = _resume(workspace, "reviewer")
    monkeypatch.setattr(launching, "sys", SimpleNamespace(stdin=_Terminal(), stdout=_Terminal()))
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    missing = _resume(workspace, "reviewer")

    assert exited.exit_code == 9
    assert failed.exit_code == claude_launch.NOT_STARTED_EXIT
    assert piped.exit_code == 1
    assert "--worktree" in piped.output
    assert missing.exit_code == claude_launch.NO_CLAUDE_EXIT
    assert missing.output.strip().splitlines()[-1] == "Error: no `claude` found on PATH"
    assert agent.calls == []
    assert _saved(workspace) == before


def test_a_snapshot_of_an_unknown_agent_is_skipped_like_any_unreadable_one(workspace: Path, agent: _Start) -> None:
    _two_launches(workspace, agent)
    (path,) = [p for p in snapshots_dir(layout_for(workspace)).glob("*.json") if "new" in p.read_text(encoding="utf-8")]
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agent"] = "gemini"
    path.write_text(json.dumps(data), encoding="utf-8")

    result = _resume(workspace, "reviewer")

    # a snapshot of an agent loadouts-io does not know is unreadable, so it is skipped: the older one is found
    assert result.exit_code == 0
    assert agent.calls[0][1] == ["--model", "old", "--resume"]


def test_dry_run_json_shows_the_resume_command_and_changes_nothing(workspace: Path, agent: _Start) -> None:
    old, _ = _two_launches(workspace, agent)
    tree = sorted(workspace.rglob("*"))

    result = _resume(workspace, old[:8], "abc", "--dry-run", "--json")

    assert result.exit_code == 0, result.output
    shown = json.loads(result.stdout)
    assert shown["args"] == ["--model", "old", "--resume", "abc"]
    assert shown["program"] == "claude"
    assert shown["snapshot_hash"] == old
    assert sorted(workspace.rglob("*")) == tree
    assert agent.calls == []


def test_dry_run_needs_no_terminal_and_with_no_snapshot_writes_nothing(
    workspace: Path, agent: _Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "env:", "  TOKEN: sekrit")
    monkeypatch.setattr(launching, "sys", SimpleNamespace(stdin=_Pipe(), stdout=_Pipe()))
    tree = sorted(workspace.rglob("*"))

    text = _resume(workspace, "reviewer", "--dry-run")
    data = _resume(workspace, "reviewer", "--dry-run", "--json")

    assert text.exit_code == data.exit_code == 0, text.output + data.output
    assert "program: claude" in text.stdout
    assert "sekrit" not in text.output + data.output
    assert "no launch snapshot of loadout 'reviewer'" in json.dumps(json.loads(data.stdout)["warnings"])
    assert sorted(workspace.rglob("*")) == tree
    assert agent.calls == []


def test_dry_run_of_a_hash_with_no_snapshot_and_of_a_broken_loadout_fails(workspace: Path, agent: _Start) -> None:
    _loadout(workspace, "reviewer", "model: [a]")

    missing = _resume(workspace, "b" * 64, "--dry-run", "--json")
    broken = _resume(workspace, "reviewer", "--dry-run", "--json")

    assert missing.exit_code == broken.exit_code == 1
    assert json.loads(broken.stdout)["error"]["payload"]["findings"]


def test_json_without_dry_run_is_refused(workspace: Path, agent: _Start) -> None:
    result = _resume(workspace, "reviewer", "--json")

    assert result.exit_code == 2
    assert "--dry-run" in result.stdout


def test_a_conversation_that_starts_with_a_dash_is_refused_before_anything_is_written_or_started(
    workspace: Path, agent: _Start
) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    result = runner.invoke(app, ["loadout", "resume", "--workspace", str(workspace), "--", "reviewer", "-abc"])

    assert result.exit_code == 2
    assert "conversation" in result.output
    assert "-abc" in result.output
    assert agent.calls == []
    assert _saved(workspace) == []


def test_launch_prints_the_resume_command_after_the_warnings_and_before_the_agent_starts(
    workspace: Path, agent: _Start
) -> None:
    _loadout(workspace, "reviewer", "output_style: A", "settings:", "  outputStyle: B")

    result = _launch(workspace)

    (content_hash,) = _saved(workspace)
    lines = result.output.splitlines()
    warning = next(i for i, line in enumerate(lines) if line.startswith("warning:"))
    resume = lines.index(f"gw loadout resume {content_hash[:8]}")
    assert warning < resume
    assert len(agent.calls) == 1


def test_the_printed_resume_prefix_is_longer_when_another_snapshot_shares_the_start(
    workspace: Path, agent: _Start
) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    assert _launch(workspace).exit_code == 0
    (first,) = _saved(workspace)
    folder = snapshots_dir(layout_for(workspace))
    twin_hash = first[:9] + ("0" if first[9] != "0" else "1") + "0" * 54
    data = json.loads((folder / f"{first}.json").read_text(encoding="utf-8"))
    data["content_hash"] = twin_hash
    (folder / f"{twin_hash}.json").write_text(json.dumps(data), encoding="utf-8")

    result = _launch(workspace)

    assert f"gw loadout resume {first[:10]}\n" in result.output
