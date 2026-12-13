"""`gw loadout launch` as a process: on a pseudo-terminal, in front of a stand-in `claude` that records its start."""

from __future__ import annotations

import json
import os
import subprocess
import sysconfig
from dataclasses import dataclass
from pathlib import Path

import helpers
import pytest
from gw_kernel.workspace.layout import layout_for
from pty_run import PtyRun, clean_environment, install_stand_ins, run_on_pty

pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs a pseudo-terminal")

SECRET = "s3cr3t-value-7f3a"


@dataclass(frozen=True)
class Started:
    run: PtyRun
    record: dict[str, object] | None

    @property
    def args(self) -> list[str]:
        assert self.record is not None, self.run
        args = self.record["args"]
        assert isinstance(args, list)
        return args


def _loadout(workspace: Path, name: str, *lines: str, agent: str = "claude") -> None:
    folder = workspace / "loadouts"
    folder.mkdir(exist_ok=True)
    front = "".join(f"{line}\n" for line in lines)
    (folder / f"{name}.md").write_text(f"---\nagent: {agent}\n{front}---\n", encoding="utf-8", newline="\n")


def _launch(
    workspace: Path,
    tmp_path: Path,
    *args: str,
    name: str = "reviewer",
    extra_env: dict[str, str] | None = None,
    path_dirs: list[Path] | None = None,
) -> Started:
    stand_ins = install_stand_ins(tmp_path / "bin", "claude", "codex")
    folder = tmp_path / "folder"
    folder.mkdir(exist_ok=True)
    record = tmp_path / "record.json"
    record.unlink(missing_ok=True)
    env = clean_environment(path_dirs or [stand_ins], {"STAND_IN_RECORD": str(record), **(extra_env or {})})
    argv = [str(helpers.console_script("gw")), "loadout", "launch", name, *args, "--workspace", str(workspace)]
    run = run_on_pty(argv, cwd=folder, env=env)
    return Started(run, json.loads(record.read_text(encoding="utf-8")) if record.exists() else None)


def _cache_files(workspace: Path) -> list[Path]:
    cache = layout_for(workspace).cache_dir / "loadouts"
    return sorted(p for p in cache.rglob("*") if p.is_file()) if cache.exists() else []


def test_claude_starts_in_this_terminal_and_folder_with_the_loadouts_arguments(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus", "effort: high", "initial_prompt: go")

    started = _launch(workspace, tmp_path)

    assert started.run.returncode == 0, started.run
    assert started.args == ["--model", "opus", "--effort", "high", "go"]
    assert started.record is not None
    assert Path(str(started.record["cwd"])).resolve() == (tmp_path / "folder").resolve()
    assert started.record["tty"] == [True, True]
    assert started.record["argv0"].endswith("claude")  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        (["--model", "sonnet"], ["--model", "sonnet", "--effort", "high", "go"]),
        (["--effort", "low"], ["--model", "opus", "--effort", "low", "go"]),
        (["--prompt", "other"], ["--model", "opus", "--effort", "high", "other"]),
        (["--prompt", ""], ["--model", "opus", "--effort", "high"]),
        (["--prompt=-x"], ["--model", "opus", "--effort", "high", "--", "-x"]),
    ],
)
def test_each_override_replaces_the_loadouts_value_for_this_launch(
    workspace: Path, tmp_path: Path, override: list[str], expected: list[str]
) -> None:
    _loadout(workspace, "reviewer", "model: opus", "effort: high", "initial_prompt: go")

    started = _launch(workspace, tmp_path, *override)

    assert started.run.returncode == 0, started.run
    assert started.args == expected


def test_path_plugins_and_the_settings_file_come_before_the_prompt_and_before_a_double_dash(
    workspace: Path, tmp_path: Path
) -> None:
    (workspace / "loadouts").mkdir()
    (workspace / "loadouts" / "plug").mkdir()
    (workspace / "loadouts" / "plug2").mkdir()
    _loadout(
        workspace,
        "reviewer",
        "model: opus",
        "plugins:",
        "  - ./plug",
        "  - ./plug2",
        "output_style: Explanatory",
        "initial_prompt: go",
    )

    plain = _launch(workspace, tmp_path)
    dashed = _launch(workspace, tmp_path, "--prompt=-x")

    plug, plug2 = str((workspace / "loadouts" / "plug").resolve()), str((workspace / "loadouts" / "plug2").resolve())
    for started, tail in ((plain, ["go"]), (dashed, ["--", "-x"])):
        args = started.args
        assert args[:2] == ["--model", "opus"]
        assert args[2:6] == ["--plugin-dir", plug, "--plugin-dir", plug2] or [
            Path(a).resolve() for a in args[3:6:2]
        ] == [Path(plug), Path(plug2)]
        assert args.count("--settings") == 1
        assert args[-len(tail) :] == tail
        assert args.index("--settings") + 1 < len(args) - len(tail)
        assert started.record is not None
        assert started.record["settings"] == {"outputStyle": "Explanatory"}


def test_the_private_settings_file_is_owner_only_in_the_cache_and_named_by_the_snapshot(
    workspace: Path, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "env:", f"  API_TOKEN: {SECRET}")
    _loadout(workspace, "other", "env:", f"  API_TOKEN: {SECRET}", "model: opus")

    first = _launch(workspace, tmp_path)
    second = _launch(workspace, tmp_path, name="other")

    paths = []
    for started in (first, second):
        assert started.record is not None
        assert started.record["settings"] == {"env": {"API_TOKEN": SECRET}}
        assert started.record["settings_mode"] == 0o600
        path = Path(str(started.record["settings_path"]))
        assert layout_for(workspace).cache_dir in path.parents
        paths.append(path)
    assert paths[0] != paths[1]
    assert all(path.is_file() for path in paths)
    assert all(
        path.stem in (p.stem for p in (layout_for(workspace).cache_dir / "loadouts").glob("*.json")) for path in paths
    )


def test_no_env_value_reaches_the_arguments_or_anything_gw_prints(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "env:", f"  API_TOKEN: {SECRET}", "settings:", "  env:", f"    OTHER: {SECRET}x")

    started = _launch(workspace, tmp_path)

    assert started.run.returncode == 0, started.run
    assert SECRET not in " ".join(started.args)
    assert SECRET not in started.run.stderr
    assert SECRET not in started.run.terminal_output


def test_an_empty_settings_object_means_no_file_and_no_flag(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    started = _launch(workspace, tmp_path)

    assert "--settings" not in started.args
    assert not (layout_for(workspace).cache_dir / "loadouts" / "settings").exists()


def test_the_callers_environment_passes_through_including_plugin_dirs(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")

    started = _launch(
        workspace,
        tmp_path,
        extra_env={"CLAUDE_CODE_PLUGIN_DIRS": "/orca/a:/orca/b", "KEPT": "yes", "STAND_IN_KEYS": "KEPT"},
    )

    assert started.record is not None
    assert started.record["env"] == {"CLAUDE_CODE_PLUGIN_DIRS": "/orca/a:/orca/b", "KEPT": "yes"}


def test_warnings_go_to_standard_error_and_do_not_stop_the_agent(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "output_style: A", "settings:", "  outputStyle: B")

    started = _launch(workspace, tmp_path)

    assert started.run.returncode == 0, started.run
    assert "warning: settings key outputStyle is set by the overlay and by a loadout field" in started.run.stderr
    assert started.record is not None


def test_the_agents_exit_code_is_passed_on(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    assert _launch(workspace, tmp_path, extra_env={"STAND_IN_EXIT": "7"}).run.returncode == 7


def test_a_loadout_with_errors_prints_its_findings_writes_nothing_and_starts_nothing(
    workspace: Path, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: [not, a, string]")

    started = _launch(workspace, tmp_path)

    assert started.run.returncode != 0
    assert "`model` must be a string" in started.run.stderr + started.run.terminal_output
    assert started.record is None
    assert _cache_files(workspace) == []


def test_a_missing_loadout_starts_nothing_and_exits_non_zero(workspace: Path, tmp_path: Path) -> None:
    started = _launch(workspace, tmp_path, name="nope")
    assert started.run.returncode != 0
    assert started.record is None
    assert _cache_files(workspace) == []


def test_no_claude_on_path_prints_one_line_and_exits_non_zero(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    empty = tmp_path / "empty"
    empty.mkdir()

    started = _launch(workspace, tmp_path, path_dirs=[empty])

    assert started.run.returncode == 127
    assert len(started.run.stderr.strip().splitlines()) == 1
    assert "claude" in started.run.stderr
    assert started.record is None
    assert not (layout_for(workspace).cache_dir / "loadouts" / "settings").exists()


def test_a_claude_that_is_gw_claude_is_not_run(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "model: opus")
    first = tmp_path / "first"
    first.mkdir()
    (first / "claude").symlink_to(Path(sysconfig.get_path("scripts")) / "gw-claude")
    stand_ins = install_stand_ins(tmp_path / "bin", "claude")

    started = _launch(workspace, tmp_path, path_dirs=[first, stand_ins])

    assert started.run.returncode == 0, started.run
    assert started.args == ["--model", "opus"]


def test_an_inherited_orca_handle_does_not_change_the_launch(
    workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_inherited")
    monkeypatch.setenv("CLAUDE_CODE_SSE_PORT", "1")
    _loadout(workspace, "reviewer", "model: opus")

    started = _launch(workspace, tmp_path, extra_env={"STAND_IN_KEYS": "ORCA_TERMINAL_HANDLE,CLAUDE_CODE_SSE_PORT"})

    assert started.record is not None
    assert started.record["env"] == {}


def test_without_a_terminal_gw_refuses_before_writing_and_names_the_ways_out(workspace: Path, tmp_path: Path) -> None:
    _loadout(workspace, "reviewer", "env:", f"  API_TOKEN: {SECRET}")
    stand_ins = install_stand_ins(tmp_path / "bin", "claude")
    record = tmp_path / "record.json"
    env = clean_environment([stand_ins], {"STAND_IN_RECORD": str(record)})

    for piped_input in (None, ""):
        done = subprocess.run(
            [str(helpers.console_script("gw")), "loadout", "launch", "reviewer", "--workspace", str(workspace)],
            stdin=subprocess.DEVNULL if piped_input is None else None,
            input=piped_input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        assert done.returncode != 0
        assert "--worktree" in done.stderr
        assert "--dry-run" in done.stderr
        assert not record.exists()
        assert _cache_files(workspace) == []


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_dry_run_shows_the_arguments_and_settings_a_real_launch_passes_to_the_stand_in(
    workspace: Path, tmp_path: Path, agent: str
) -> None:
    lines = ["model: opus", "initial_prompt: go", "env:", f"  API_TOKEN: {SECRET}"]
    if agent == "claude":
        lines += ["settings:", "  env:", f"    OTHER: {SECRET}x", "  outputStyle: terse"]
    _loadout(workspace, "reviewer", *lines, agent=agent)
    before = _cache_files(workspace)
    stand_ins = install_stand_ins(tmp_path / "bin", agent)
    base = [str(helpers.console_script("gw")), "loadout", "launch", "reviewer", "--effort", "low"]
    done = subprocess.run(
        [*base, "--dry-run", "--json", "--workspace", str(workspace)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=clean_environment([stand_ins], {}),
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert _cache_files(workspace) == before
    assert SECRET not in done.stdout + done.stderr

    started = _launch(workspace, tmp_path, "--effort", "low")
    shown = json.loads(done.stdout)
    assert shown["args"] == started.args
    assert started.record is not None
    if agent == "claude":
        masked = {"outputStyle": "terse", "env": {"API_TOKEN": "<set>", "OTHER": "<set>"}}
        assert shown["settings"] == masked
        assert started.record["settings"] == {
            "outputStyle": "terse",
            "env": {"API_TOKEN": SECRET, "OTHER": f"{SECRET}x"},
        }
    else:
        assert shown["settings"] == {}
        assert shown["env"] == {"API_TOKEN": "<set>"}


def test_codex_starts_with_the_loadouts_arguments_and_its_env_over_the_callers(workspace: Path, tmp_path: Path) -> None:
    _loadout(
        workspace,
        "reviewer",
        "model: gpt",
        "effort: high",
        "initial_prompt: go",
        "env:",
        f"  API_TOKEN: {SECRET}",
        agent="codex",
    )

    started = _launch(
        workspace,
        tmp_path,
        extra_env={"API_TOKEN": "caller", "KEPT": "yes", "STAND_IN_KEYS": "API_TOKEN,KEPT"},
    )

    assert started.run.returncode == 0, started.run
    assert started.args == ["--model", "gpt", "-c", 'model_reasoning_effort="high"', "go"]
    assert started.record is not None
    assert started.record["argv0"].endswith("codex")  # type: ignore[union-attr]
    assert started.record["env"] == {"API_TOKEN": SECRET, "KEPT": "yes"}
    assert "settings" not in started.record
    assert "--settings" not in started.args
    assert "--plugin-dir" not in started.args
    assert SECRET not in " ".join(started.args)
    assert SECRET not in started.run.stderr
    assert SECRET not in started.run.terminal_output
    assert not (layout_for(workspace).cache_dir / "loadouts" / "settings").exists()


@pytest.mark.parametrize(
    ("line", "field"),
    [
        ("output_style: A", "output_style"),
        ("permission_mode: plan", "permission_mode"),
        ("disable_skills: [x]", "disable_skills"),
        ("context_scripts: [x.sh]", "context_scripts"),
    ],
)
def test_each_field_codex_cannot_honour_is_a_warning_on_standard_error(
    workspace: Path, tmp_path: Path, line: str, field: str
) -> None:
    _loadout(workspace, "reviewer", line, agent="codex")

    started = _launch(workspace, tmp_path)

    assert started.run.returncode == 0, started.run
    assert f"warning: `{field}` is set, but codex cannot honour it; it is dropped at launch" in started.run.stderr


def test_codex_overrides_the_terminal_check_missing_program_and_exit_code_behave_as_for_claude(
    workspace: Path, tmp_path: Path
) -> None:
    _loadout(workspace, "reviewer", "model: gpt", "initial_prompt: go", agent="codex")

    overridden = _launch(workspace, tmp_path, "--model", "o3", "--prompt", "", extra_env={"STAND_IN_EXIT": "5"})
    empty = tmp_path / "empty"
    empty.mkdir()
    missing = _launch(workspace, tmp_path, path_dirs=[empty])

    assert overridden.run.returncode == 5
    assert overridden.args == ["--model", "o3"]
    assert missing.run.returncode == 127
    assert missing.run.stderr.strip() == "Error: no `codex` found on PATH"
