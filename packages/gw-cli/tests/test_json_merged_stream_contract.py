"""The `--json` contract a caller can rely on: `gw … --json 2>&1` is exactly one JSON document.

Every case runs the installed console script with stderr merged into stdout, from a
directory outside any workspace and with `GRAPH_WORKS_DIR` unset, so the only text on the
combined stream is what `gw` itself writes. One representative invocation per `--json`
family; each expected exit code is the one the same invocation returned before the
parseable-output work (commit a75ee4cc), except `version --json`, which did not exist then.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import helpers
import pytest
from code_graph_io.testing import raw_graph_conn
from gw_cli.cli import app
from typer.testing import CliRunner

_WORKSPACE = "<workspace>"
_MISSING = "<missing>"
#: The same workspace with an empty code graph built, so graph verbs reach core's own refusals.
_GRAPHED = "<graphed>"

# (id, argv, expected exit code, top-level key the document must carry)
_CASES: list[tuple[str, list[str], int, str]] = [
    ("work-next-unknown-path", ["work", "next", "nope/item", "--json", "--workspace", _WORKSPACE], 7, "error"),
    ("work-advance-no-path", ["work", "advance", "--json"], 2, "error"),
    ("wiki-lint-no-workspace", ["wiki", "lint", "--json"], 3, "error"),
    ("scan-exclusive-modes", ["scan", "--emit-worklist", "--apply", "--json"], 2, "error"),
    ("graph-describe-no-workspace", ["graph", "describe", "--json"], 3, "error"),
    ("graph-describe-no-graph", ["graph", "describe", "--json", "--workspace", _WORKSPACE], 3, "error"),
    ("graph-describe-not-found", ["graph", "describe", "--json", "--workspace", _GRAPHED], 1, "error"),
    (
        "graph-describe-bad-kind",
        ["graph", "describe", "x", "--kind", "bad", "--json", "--workspace", _GRAPHED],
        1,
        "error",
    ),
    ("graph-find-bad-kind", ["graph", "find", "--kind", "bogus", "--json", "--workspace", _GRAPHED], 1, "error"),
    ("config-get-unknown-key", ["config", "get", "no.such.key", "--json", "--workspace", _WORKSPACE], 1, "error"),
    ("agent-config-no-workspace", ["agent-config", "show", "--json"], 3, "error"),
    ("repo-restore-no-workspace", ["repo", "restore", "--json"], 3, "error"),
    ("util-read-index-missing", ["util", "read-index", "--json", "--workspace", _MISSING], 3, "error"),
    ("help-unknown-path", ["help", "nope", "--json"], 2, "error"),
    ("version", ["version", "--json"], 0, "cli"),
]


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "GRAPH_WORKS_DIR"}
    return {**env, "COLUMNS": "80", "NO_COLOR": "1", "TERM": "dumb"}


def _gw_merged(cwd: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(helpers.console_script("gw")), *argv],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        env=_env(),
        check=False,
    )


@pytest.mark.parametrize(("argv", "exit_code", "key"), [c[1:] for c in _CASES], ids=[c[0] for c in _CASES])
def test_merged_stream_parses(workspace: Path, tmp_path: Path, argv: list[str], exit_code: int, key: str) -> None:
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    substitutions = {_WORKSPACE: str(workspace), _MISSING: str(tmp_path / "missing")}
    if _GRAPHED in argv:
        raw_graph_conn(graph_dir=workspace / ".gw" / "cache").close()
        substitutions[_GRAPHED] = str(workspace)
    resolved = [substitutions.get(arg, arg) for arg in argv]

    completed = _gw_merged(cwd, *resolved)

    doc = json.loads(completed.stdout)
    assert key in doc, completed.stdout
    assert completed.returncode == exit_code, completed.stdout
    if key == "error":
        assert doc["error"]["exit_code"] == exit_code


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True, encoding="utf-8")


def _commit_all(root: Path, message: str) -> None:
    for args in (
        ("init", "-q", "-b", "main"),
        ("config", "user.name", "Test"),
        ("config", "user.email", "test@example.com"),
        ("add", "."),
        ("commit", "-q", "-m", message),
    ):
        _git(root, *args)


def test_merged_stream_with_child_process_stderr(workspace: Path, tmp_path: Path) -> None:
    """`gw work place --ensure --json` shells out to git; the merged stream is still one document.

    The code repository carries a `post-checkout` hook that writes a stderr line and leaves
    a marker, so the `git worktree add` placement runs provably makes a git child write to
    stderr. Placement's git runner captures each child's stderr itself (and drops it on
    success), so the line reaches neither the merged stream nor `warnings`: what this pins
    is that no git chatter escapes around the document.
    """
    repo = tmp_path / "code"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "main.py").write_text("pass\n", encoding="utf-8", newline="\n")
    _commit_all(repo, "Initial")
    hook = repo / ".git" / "hooks" / "post-checkout"
    marker = tmp_path / "hook-ran"
    hook.write_text(
        f"#!/bin/sh\necho 'hook: child stderr line' >&2\ntouch '{marker.as_posix()}'\n", encoding="utf-8", newline="\n"
    )
    hook.chmod(0o755)
    manifest = workspace / "workspace.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "repositories: {}", f"repositories:\n  code:\n    path: {repo.as_posix()}"
        ),
        encoding="utf-8",
        newline="\n",
    )
    filed = CliRunner().invoke(
        app,
        [
            *("work", "file", "--title", "Placed", "--kind", "Feature", "--summary", "d", "--affects", "src"),
            *("--workspace", str(workspace), "--json"),
        ],
    )
    assert filed.exit_code == 0, filed.output
    path = json.loads(filed.stdout)["path"]
    _commit_all(workspace, "Initial workspace")
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()

    completed = _gw_merged(cwd, "work", "place", path, "--ensure", "--json", "--workspace", str(workspace))

    assert completed.returncode == 0, completed.stdout
    doc = json.loads(completed.stdout)
    assert doc["chain"][0]["action"] == "created"
    assert isinstance(doc["warnings"], list)
    assert marker.exists(), "the post-checkout hook never ran, so no git child wrote to stderr"
    assert "hook: child stderr line" not in completed.stdout
