"""Dispatch leaves a loadout note, then `gw-claude` started in the worktree finds and applies it."""

from __future__ import annotations

import json
from pathlib import Path

from gw_kernel.workspace.loadout_notes import read_loadout_note, read_loadout_receipt
from gw_kernel.workspace.loadouts import run_loadout_show
from test_claude_launch import _run
from test_work_dispatch_cli import KEY, app, dispatch_env, invoke, runner  # noqa: F401 - registered pytest fixture

HANDLE = "term_e2e"
LOADOUT = "---\nagent: claude\nmodel: opus\noutput_style: Explanatory\nenv:\n  API_TOKEN: s3cr3t\n---\n"


def test_the_wrapper_started_in_the_dispatched_worktree_finds_the_note_dispatch_left(
    dispatch_env,  # noqa: F811
    stand_in: Path,
    tmp_path: Path,
) -> None:
    root, plan_path, _port = dispatch_env
    folder = root / "loadouts"
    folder.mkdir()
    (folder / "rev.md").write_text(LOADOUT, encoding="utf-8", newline="\n")
    from gw_kernel.workspace.discovery import resolve

    layout = resolve(workspace=root)
    resolved = run_loadout_show(layout, "rev").resolved
    assert resolved is not None
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["dispatches"][0]["loadout"] = {"name": "rev", "content_hash": resolved.content_hash}
    plan_path.write_text(json.dumps(plan), encoding="utf-8", newline="\n")

    done = invoke(root, "dispatch", KEY, "--plan", str(plan_path), "--run", "run_1", "--no-probe")

    assert done.exit_code == 0, done.output
    worktree = Path(plan["dispatches"][0]["placement"]["worktree"])
    note = read_loadout_note(layout, worktree)
    assert note is not None and (note.loadout, note.dispatch_key) == ("rev", KEY)

    record = tmp_path / "record.json"
    started = _run(
        worktree, [stand_in], ["--dangerously-skip-permissions"], record, extra_env={"ORCA_TERMINAL_HANDLE": HANDLE}
    )

    assert started.returncode == 0, started.stderr
    seen = json.loads(record.read_text(encoding="utf-8"))
    assert "--settings" in seen["args"]
    receipt = read_loadout_receipt(layout, worktree, token=note.token)
    assert receipt is not None
    assert (receipt.outcome, receipt.terminal_handle, receipt.snapshot_hash) == (
        "applied",
        HANDLE,
        resolved.content_hash,
    )


def test_dispatch_reports_the_loadout_outcome_in_its_text_and_json_output(dispatch_env) -> None:  # noqa: F811
    root, plan_path, _port = dispatch_env
    folder = root / "loadouts"
    folder.mkdir()
    (folder / "rev.md").write_text(LOADOUT, encoding="utf-8", newline="\n")
    from gw_kernel.workspace.discovery import resolve

    resolved = run_loadout_show(resolve(workspace=root), "rev").resolved
    assert resolved is not None
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["dispatches"][0]["loadout"] = {"name": "rev", "content_hash": resolved.content_hash}
    plan_path.write_text(json.dumps(plan), encoding="utf-8", newline="\n")

    text = runner.invoke(
        app,
        ["work", "dispatch", KEY, "--plan", str(plan_path), "--run", "run_1", "--no-probe", "--workspace", str(root)],
    )
    assert text.exit_code == 0, text.output
    assert f"loadout {KEY}: unconfirmed: not checked" in text.stdout

    again = invoke(root, "dispatch", KEY, "--plan", str(plan_path), "--run", "run_1", "--no-probe")
    assert again.exit_code == 0, again.output
    loadout = json.loads(again.stdout)["loadout"]
    assert loadout["outcome"] == "unconfirmed" and "not checked" in loadout["detail"] and loadout["warnings"] == []
