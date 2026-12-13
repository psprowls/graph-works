"""`gw work next` and `gw work orchestrate` show the loadout and every warning dispatch would give."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from gw_cli.cli import app
from gw_kernel.workspace.dispatch_config import load_dispatch_config
from gw_kernel.workspace.layout import layout_for
from gw_orchestrate.commands import run_orchestrate
from gw_work.commands import run_next
from okf_io import load
from typer.testing import CliRunner

runner = CliRunner()

LOADOUT = "---\nagent: claude\nmodel: opus\nplugins: [a@b]\nenv:\n  TOKEN: s3cr3t-value\npermission_mode: plan\n---\n"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "works"
    result = runner.invoke(app, ["bootstrap", "--topic", "Demo", "--workspace", str(root)])
    assert result.exit_code == 0, result.output
    return root


def _file(workspace: Path) -> str:
    args = ["work", "file", "--title", "Alpha", "--kind", "Feature", "--summary", "One line"]
    result = runner.invoke(app, [*args, "--workspace", str(workspace), "--json"])
    assert result.exit_code == 0, result.output
    return str(json.loads(result.stdout)["path"])


def _use_loadout(workspace: Path, path: str, *, code: bool) -> None:
    (workspace / "loadouts").mkdir()
    (workspace / "loadouts" / "x.md").write_text(LOADOUT, encoding="utf-8", newline="\n")
    (workspace / "workflow.yaml").write_text("pipeline:\n  rules:\n  - match: {}\n    loadout: x\n", encoding="utf-8")
    page = workspace / "okf" / f"{path}.md"
    document = load(page)
    document.set("affects", ["packages/a"] if code else ["gw:workspace"])
    page.write_text(document.serialize(), encoding="utf-8")
    if code:
        repo = workspace.parent / "code"
        repo.mkdir()
        subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.test"]
        subprocess.run(
            ["git", "-C", str(repo), *identity, "commit", "--allow-empty", "-m", "base"],
            check=True,
            capture_output=True,
        )
        manifest = workspace / "workspace.yaml"
        text = manifest.read_text(encoding="utf-8")
        manifest.write_text(
            text.replace("repositories: {}", f'repositories:\n  code:\n    path: "{repo}"'), encoding="utf-8"
        )


def _both(workspace: Path, path: str) -> tuple[dict, dict]:
    nxt = runner.invoke(app, ["work", "next", path, "--workspace", str(workspace), "--json"])
    plan = runner.invoke(app, ["work", "orchestrate", path, "--workspace", str(workspace), "--json"])
    assert nxt.exit_code == plan.exit_code == 0, (nxt.output, plan.output)
    return json.loads(nxt.stdout), json.loads(plan.stdout)


@pytest.mark.parametrize("code", [True, False])
def test_next_gives_the_same_loadout_warnings_as_the_plan(workspace: Path, code: bool) -> None:
    path = _file(workspace)
    _use_loadout(workspace, path, code=code)

    nxt, plan = _both(workspace, path)

    planned = plan["dispatches"][0]["loadout"]
    assert nxt["loadout"] == planned
    assert planned["name"] == "x" and len(planned["content_hash"]) == 64
    assert ("env" in planned["dropped"]) is (not code)
    assert "permission_mode" in planned["dropped"]
    assert "s3cr3t-value" not in json.dumps([nxt, plan])


def test_a_dispatch_without_a_loadout_says_so_in_the_plan_and_next_omits_it(workspace: Path) -> None:
    path = _file(workspace)

    nxt, plan = _both(workspace, path)

    assert plan["dispatches"][0]["loadout"] is None
    assert "loadout" not in nxt


def test_human_output_names_the_loadout_its_hash_and_each_warning(workspace: Path) -> None:
    path = _file(workspace)
    _use_loadout(workspace, path, code=False)
    nxt, _plan = _both(workspace, path)
    expected = nxt["loadout"]

    for command in ("next", "orchestrate"):
        result = runner.invoke(app, ["work", command, path, "--workspace", str(workspace)])
        assert result.exit_code == 0, result.output
        assert "  loadout=x" in result.output
        assert f"  loadout hash={expected['content_hash']}" in result.output
        for warning in expected["warnings"]:
            assert f"[warn] {warning}" in result.output
        assert "s3cr3t-value" not in result.output


def test_no_repr_of_a_dispatch_result_shows_an_env_value(workspace: Path) -> None:
    path = _file(workspace)
    _use_loadout(workspace, path, code=True)
    layout = layout_for(workspace)

    config = load_dispatch_config(layout)
    next_result = run_next(layout, path)
    plan = run_orchestrate(layout, path).plan

    assert next_result.dispatch_resolution is not None and next_result.dispatch_resolution.profile.loadout is not None
    for shown in (config, config.rules, next_result.dispatch_resolution, next_result, plan):
        assert "s3cr3t-value" not in repr(shown)
