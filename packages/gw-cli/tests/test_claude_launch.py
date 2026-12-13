"""`gw-claude` as a process, in front of a stand-in `claude` on a controlled PATH."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import sysconfig
from pathlib import Path

import gw_cli
import pytest
from gw_cli import claude_launch


def _run(
    cwd: Path,
    path_dirs: list[Path],
    args: list[str],
    record: Path,
    *,
    extra_env: dict[str, str] | None = None,
    stdin: str = "",
    command: list[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.pathsep.join(str(d) for d in path_dirs),
        "STAND_IN_RECORD": str(record),
        **(extra_env or {}),
    }
    return subprocess.run(
        [*(command or [sys.executable, "-m", "gw_cli.claude_launch"]), *args],
        cwd=cwd,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _workspace(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "workspace.yaml").write_text("{}\n", encoding="utf-8", newline="\n")
    return root


def test_passes_arguments_directory_environment_streams_and_exit_code(stand_in: Path, tmp_path: Path) -> None:
    record = tmp_path / "record.json"
    work = tmp_path / "elsewhere"
    work.mkdir()
    args = ["--plugin-dir", "/x y", "-p", "", "--", "--weird=1", "é"]
    done = _run(
        work,
        [stand_in],
        args,
        record,
        extra_env={"STAND_IN_SAY": "hi", "STAND_IN_EXIT": "7"},
        stdin="piped in",
    )
    seen = json.loads(record.read_text(encoding="utf-8"))
    assert seen["args"] == args
    assert Path(seen["cwd"]).resolve() == work.resolve()
    assert seen["env"] == {"STAND_IN_RECORD": str(record), "STAND_IN_SAY": "hi", "STAND_IN_EXIT": "7"}
    assert seen["stdin"] == "piped in"
    assert done.stdout == "out:hi\n"
    assert done.stderr == "err\n"
    assert done.returncode == 7


def test_inside_a_workspace_the_arguments_are_unchanged_for_now(stand_in: Path, tmp_path: Path) -> None:
    record = tmp_path / "record.json"
    inner = _workspace(tmp_path / "ws") / "a" / "b"
    inner.mkdir(parents=True)
    done = _run(inner, [stand_in], ["--model", "m"], record)
    assert done.returncode == 0
    assert json.loads(record.read_text(encoding="utf-8"))["args"] == ["--model", "m"]


def test_the_installed_console_script_is_a_separate_command(stand_in: Path, tmp_path: Path) -> None:
    script = Path(sysconfig.get_path("scripts")) / ("gw-claude.exe" if os.name == "nt" else "gw-claude")
    assert script.is_file()
    record = tmp_path / "record.json"
    done = _run(tmp_path, [stand_in], ["--version"], record, command=[str(script)])
    assert done.returncode == 0
    assert json.loads(record.read_text(encoding="utf-8"))["args"] == ["--version"]


@pytest.mark.parametrize("failure", ["ImportError('broken checkout')", "SyntaxError('bad module')", "RuntimeError()"])
def test_a_failure_applying_a_loadout_starts_claude_with_the_original_arguments(
    stand_in: Path, tmp_path: Path, failure: str
) -> None:
    record = tmp_path / "record.json"
    workspace = _workspace(tmp_path / "ws")
    driver = (
        "import sys\n"
        "from gw_cli import claude_launch\n"
        f"def broken(*a, **k):\n    raise {failure}\n"
        "claude_launch.apply_loadout = broken\n"
        "sys.exit(claude_launch.main(sys.argv[1:]))\n"
    )
    done = _run(workspace, [stand_in], ["--flag", "v"], record, command=[sys.executable, "-c", driver])
    assert done.returncode == 0
    assert json.loads(record.read_text(encoding="utf-8"))["args"] == ["--flag", "v"]


def test_no_claude_exits_non_zero_with_one_line(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    done = _run(tmp_path, [empty], ["x"], tmp_path / "record.json")
    assert done.returncode == claude_launch.NO_CLAUDE_EXIT
    assert done.stdout == ""
    assert done.stderr.splitlines() == ["gw-claude: no `claude` found on PATH"]


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_claude_that_links_to_gw_claude_is_skipped(stand_in: Path, tmp_path: Path) -> None:
    script = Path(sysconfig.get_path("scripts")) / "gw-claude"
    first = tmp_path / "first"
    first.mkdir()
    (first / "claude").symlink_to(script)
    record = tmp_path / "record.json"
    done = _run(tmp_path, [first, stand_in], ["a"], record, command=[str(first / "claude")])
    assert done.returncode == 0
    assert json.loads(record.read_text(encoding="utf-8"))["args"] == ["a"]


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_only_a_link_to_itself_on_path_means_no_claude(tmp_path: Path) -> None:
    script = Path(sysconfig.get_path("scripts")) / "gw-claude"
    only = tmp_path / "only"
    only.mkdir()
    (only / "claude").symlink_to(script)
    done = _run(tmp_path, [only], [], tmp_path / "record.json", command=[str(only / "claude")])
    assert done.returncode == claude_launch.NO_CLAUDE_EXIT


@pytest.mark.skipif(os.name == "nt", reason="exec bit")
def test_a_claude_that_cannot_be_executed_reports_one_line(tmp_path: Path) -> None:
    bad = tmp_path / "bad"
    bad.mkdir()
    claude = bad / "claude"
    claude.write_text("not a program\n", encoding="utf-8", newline="\n")
    claude.chmod(0o755)
    done = _run(tmp_path, [bad], [], tmp_path / "record.json")
    assert done.returncode == claude_launch.NOT_STARTED_EXIT
    assert len(done.stderr.splitlines()) == 1
    assert done.stderr.startswith("gw-claude: could not start ")


def test_where_a_process_cannot_replace_itself_claude_runs_as_a_child(stand_in: Path, tmp_path: Path) -> None:
    record = tmp_path / "record.json"
    driver = (
        "import sys\n"
        "from gw_cli import claude_launch\n"
        "claude = claude_launch.find_claude()\n"
        "sys.exit(claude_launch.start(claude, sys.argv[1:], replace=False))\n"
    )
    done = _run(
        tmp_path,
        [stand_in],
        ["--x", "1"],
        record,
        extra_env={"STAND_IN_EXIT": "5"},
        command=[sys.executable, "-c", driver],
    )
    assert done.returncode == 5
    assert done.stdout == "out:\n"
    assert json.loads(record.read_text(encoding="utf-8"))["args"] == ["--x", "1"]


def test_a_program_other_than_claude_is_found_and_started_under_its_own_name_and_environment(
    stand_in: Path, tmp_path: Path
) -> None:
    (stand_in / "codex").write_bytes((stand_in / "claude").read_bytes())
    (stand_in / "codex").chmod(0o755)
    record = tmp_path / "record.json"
    driver = (
        "import os, sys\n"
        "from gw_cli import claude_launch\n"
        "assert claude_launch.find_program('nothing-by-this-name') is None\n"
        "codex = claude_launch.find_program('codex')\n"
        "env = {**os.environ, 'STAND_IN_EXTRA': 'laid-over'}\n"
        "sys.exit(claude_launch.start(codex, sys.argv[1:], replace=False, name='codex', env=env))\n"
    )
    done = _run(tmp_path, [stand_in], ["--x"], record, command=[sys.executable, "-c", driver])
    assert done.returncode == 0
    seen = json.loads(record.read_text(encoding="utf-8"))
    assert seen["args"] == ["--x"]
    assert seen["env"]["STAND_IN_EXTRA"] == "laid-over"


@pytest.mark.skipif(os.name == "nt", reason="exec")
def test_becoming_a_program_gives_it_the_given_environment(stand_in: Path, tmp_path: Path) -> None:
    record = tmp_path / "record.json"
    driver = (
        "import os, sys\n"
        "from gw_cli import claude_launch\n"
        "env = {**os.environ, 'STAND_IN_EXTRA': 'laid-over'}\n"
        f"claude_launch.start({str(stand_in / 'claude')!r}, ['a'], replace=True, name='codex', env=env)\n"
    )
    done = _run(tmp_path, [stand_in], [], record, command=[sys.executable, "-c", driver])
    assert done.returncode == 0
    seen = json.loads(record.read_text(encoding="utf-8"))
    assert seen["args"] == ["a"]
    assert seen["env"]["STAND_IN_EXTRA"] == "laid-over"


def _third_party_loaded(workspace: Path | None, tmp_path: Path) -> list[str]:
    code = (
        "import json, os, sys\n"
        "from gw_cli import claude_launch\n"
        "claude_launch._arguments(['x'])\n"
        "std = set(sys.stdlib_module_names) | {'gw_cli', '__main__'}\n"
        "print(json.dumps(sorted(m for m in sys.modules if m.split('.')[0] not in std and not m.startswith('_'))))\n"
    )
    # An inherited Orca handle makes the wrapper treat the start as a worker's and import the loadout code.
    environment = {key: value for key, value in os.environ.items() if key != claude_launch.HANDLE_VARIABLE}
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=workspace or tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return list(json.loads(done.stdout.splitlines()[-1]))


def test_only_the_standard_library_is_imported_outside_and_inside_a_workspace(tmp_path: Path) -> None:
    assert _third_party_loaded(None, tmp_path) == []
    assert _third_party_loaded(_workspace(tmp_path / "ws"), tmp_path) == []


def test_the_package_init_imports_nothing_the_wrapper_would_inherit() -> None:
    tree = ast.parse(Path(gw_cli.__file__).read_text(encoding="utf-8"))
    imported = [
        alias.name if isinstance(node, ast.Import) else node.module
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in (node.names if isinstance(node, ast.Import) else [None])
    ]
    assert set(imported) <= {"__future__"}


def test_the_module_imports_only_the_standard_library_at_module_level() -> None:
    tree = ast.parse(Path(claude_launch.__file__).read_text(encoding="utf-8"))
    top = {
        (node.module or "").split(".")[0] if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0]
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in (node.names if isinstance(node, ast.Import) else [None])
    }
    assert top <= set(sys.stdlib_module_names)


def test_find_workspace_walks_up_and_gives_up(tmp_path: Path) -> None:
    root = _workspace(tmp_path / "ws")
    deep = root / "a" / "b"
    deep.mkdir(parents=True)
    assert claude_launch.find_workspace(deep) == root


def test_in_process_failure_falls_back_to_the_original_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_workspace(tmp_path / "ws"))

    def broken(*_args: object) -> list[str]:
        raise ImportError("broken")

    monkeypatch.setattr(claude_launch, "apply_loadout", broken)
    assert claude_launch._arguments(["a", "--", "b"]) == ["a", "--", "b"]


def test_in_process_find_claude_skips_self_and_empty_entries(
    stand_in: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = tmp_path / "own"
    own.mkdir()
    shim = own / "claude"
    shim.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    shim.chmod(0o755)
    monkeypatch.setattr(sys, "argv", [str(shim)])
    search = os.pathsep.join(["", str(own), str(stand_in)])
    assert claude_launch.find_claude(search) == str(stand_in / "claude")
    monkeypatch.setenv("PATH", str(stand_in))
    assert claude_launch.find_claude() == str(stand_in / "claude")


def test_in_process_start_as_a_child_returns_the_exit_code(stand_in: Path, tmp_path: Path) -> None:
    os.environ["STAND_IN_RECORD"] = str(tmp_path / "r.json")
    try:
        assert claude_launch.start(str(stand_in / "claude"), ["z"], replace=False) == 0
    finally:
        del os.environ["STAND_IN_RECORD"]
