"""`resolve_workspace()` (D-002) — `gw_kernel.workspace.discovery.resolve` mocked, per the
design spec's own test strategy: `gw-kernel` is a real dependency of this package (Task 1),
so `monkeypatch.setattr` on the real imported name is enough — no `sys.modules` injection needed.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import typer
from gw_kernel.workspace.errors import WorkspaceNotFound
from gw_kernel.workspace.layout import WorkspaceLayout


@pytest.fixture
def fake_resolve(monkeypatch):
    """Patch `gw_kernel.workspace.discovery.resolve` (the name `workspace_resolution.py`
    imports) and return the call log."""
    calls: list[dict[str, object]] = []

    def _fake(*, workspace=None, cwd=None, environ=None):
        calls.append({"workspace": workspace, "cwd": cwd, "environ": environ})
        if workspace == "__missing__":
            raise WorkspaceNotFound("no workspace.yaml here")
        return WorkspaceLayout(
            root=Path(workspace or "/default"),
            config_dir=Path("/default/.gw"),
            cache_dir=Path("/default/.gw/cache"),
            bundle_dir=Path("/default/okf"),
            worktrees_dir=Path("/default/.gw/worktrees"),
        )

    monkeypatch.setattr("gw_cli.workspace_resolution.discovery.resolve", _fake)
    return calls


def test_forwards_workspace_cwd_and_environ(fake_resolve, monkeypatch, tmp_path) -> None:
    from gw_cli.workspace_resolution import resolve_workspace

    monkeypatch.chdir(tmp_path)
    expected_cwd = Path.cwd()

    result = resolve_workspace("/explicit/path")

    assert fake_resolve == [{"workspace": "/explicit/path", "cwd": expected_cwd, "environ": os.environ}]
    assert result.root == Path("/explicit/path")


def test_empty_workspace_string_becomes_none(fake_resolve) -> None:
    from gw_cli.workspace_resolution import resolve_workspace

    resolve_workspace("")

    assert fake_resolve[0]["workspace"] is None


def test_workspace_not_found_exits_not_initialized(fake_resolve, capsys) -> None:
    from gw_cli import exit_codes
    from gw_cli.workspace_resolution import resolve_workspace

    with pytest.raises(typer.Exit) as exc_info:
        resolve_workspace("__missing__")

    assert exc_info.value.exit_code == exit_codes.NOT_INITIALIZED
    assert "no workspace.yaml here" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("command", "literal_command"),
    ((("work", "status"), "work status"), (("wiki", "lint"), "wiki lint")),
)
def test_missing_workspace_json_envelope(tmp_path: Path, command: tuple[str, ...], literal_command: str) -> None:
    import json

    from gw_cli import exit_codes
    from gw_cli.cli import app
    from typer.testing import CliRunner

    empty = tmp_path / "empty"
    empty.mkdir()
    result = CliRunner().invoke(app, [*command, "--json", "--workspace", str(empty)])

    assert result.exit_code == exit_codes.NOT_INITIALIZED
    assert result.stderr == ""
    error = json.loads(result.stdout)["error"]
    assert error["command"] == literal_command
    assert error["reason"] == "workspace"
    assert error["exit_code"] == exit_codes.NOT_INITIALIZED
    assert error["payload"] is None
