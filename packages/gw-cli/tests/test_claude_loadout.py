"""`gw-claude` applying a loadout note, as a process in front of a stand-in `claude`."""

from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from gw_cli import claude_launch, claude_loadout
from gw_kernel.workspace.discovery import resolve
from gw_kernel.workspace.layout import WorkspaceLayout
from gw_kernel.workspace.loadout_notes import (
    LoadoutNote,
    LoadoutReceipt,
    notes_dir,
    read_loadout_receipt,
    write_loadout_note,
    write_loadout_receipt,
)
from gw_kernel.workspace.loadouts import run_loadout_resolve_for_launch
from test_claude_launch import _run

SECRET = "s3cr3t-value-XYZ"
HANDLE = "term_abc"

LOADOUT = f"""---
agent: claude
output_style: Explanatory
plugins:
  - ./plug
context_scripts:
  - ./hello.sh
env:
  API_TOKEN: {SECRET}
settings:
  fastMode: true
---
"""


@dataclass
class World:
    layout: WorkspaceLayout
    worktree: Path
    note: LoadoutNote
    record: Path


def _world(tmp_path: Path, *, loadout: str = LOADOUT, snapshot: bool = True) -> World:
    root = tmp_path / "ws"
    (root / "loadouts" / "plug").mkdir(parents=True)
    (root / "workspace.yaml").write_text("{}\n", encoding="utf-8", newline="\n")
    (root / "loadouts" / "rev.md").write_text(loadout, encoding="utf-8", newline="\n")
    layout = resolve(workspace=root)
    worktree = layout.worktrees_dir / "wt"
    worktree.mkdir(parents=True)
    launch = run_loadout_resolve_for_launch(layout, "rev")
    assert launch.resolved is not None
    note = LoadoutNote("rev", launch.resolved.content_hash, "work/x:execute", "tok-1")
    if not snapshot:
        (layout.cache_dir / "loadouts" / f"{note.snapshot_hash}.json").unlink()
    write_loadout_note(layout, worktree, note)
    return World(layout, worktree, note, tmp_path / "record.json")


def _start(world: World, stand_in: Path, args: list[str], *, handle: str | None = HANDLE) -> dict[str, object]:
    env = {} if handle is None else {"ORCA_TERMINAL_HANDLE": handle}
    done = _run(world.worktree, [stand_in], args, world.record, extra_env=env)
    assert done.returncode == 0, done.stderr
    seen: dict[str, object] = json.loads(world.record.read_text(encoding="utf-8"))
    return seen


def _args(seen: dict[str, object]) -> list[str]:
    value = seen["args"]
    assert isinstance(value, list)
    return [str(item) for item in value]


def _settings_file(args: list[str]) -> dict[str, object]:
    assert args.count("--settings") == 1
    path = Path(args[args.index("--settings") + 1])
    assert path.parent.name == "notes" and path.name.endswith(".settings.json")
    loaded: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def test_a_note_adds_plugin_dirs_and_a_private_settings_file_and_a_receipt(world_args: tuple[World, list[str]]) -> None:
    world, args = world_args
    assert args[:3] == ["--plugin-dir", "orca-plugin", "--dangerously-skip-permissions"]
    assert args.count("--plugin-dir") == 2
    assert str(world.layout.root / "loadouts" / "plug") in args
    assert "orca-plugin" in args
    settings = _settings_file(args)
    assert settings["outputStyle"] == "Explanatory"
    assert settings["fastMode"] is True
    assert settings["env"] == {"API_TOKEN": SECRET}
    receipt = read_loadout_receipt(world.layout, world.worktree, token="tok-1")
    assert receipt is not None
    assert (receipt.outcome, receipt.terminal_handle) == ("applied", HANDLE)
    assert receipt.snapshot_hash == world.note.snapshot_hash


@pytest.fixture
def world_args(tmp_path: Path, stand_in: Path) -> tuple[World, list[str]]:
    world = _world(tmp_path)
    seen = _start(world, stand_in, ["--plugin-dir", "orca-plugin", "--dangerously-skip-permissions"])
    return world, _args(seen)


def test_the_settings_file_is_owner_only_and_no_env_value_is_anywhere_else(
    world_args: tuple[World, list[str]],
) -> None:
    world, args = world_args
    path = Path(args[args.index("--settings") + 1])
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert SECRET not in " ".join(args)
    for file in notes_dir(world.layout).iterdir():
        if file != path:
            assert SECRET not in file.read_text(encoding="utf-8")
    note_text = next(notes_dir(world.layout).glob("*.note.json")).read_text(encoding="utf-8")
    assert set(json.loads(note_text)) == {"version", "loadout", "snapshot_hash", "dispatch_key", "token"}


def test_orca_settings_as_json_text_merge_with_the_loadout_winning_and_both_hooks_kept(
    tmp_path: Path, stand_in: Path
) -> None:
    world = _world(tmp_path)
    orca = json.dumps({"fastMode": False, "extra": 1, "hooks": {"SessionStart": [{"matcher": "orca", "hooks": []}]}})
    args = _args(_start(world, stand_in, ["--settings", orca, "--model", "m"]))
    settings = _settings_file(args)
    assert settings["fastMode"] is True
    assert settings["extra"] == 1
    hooks = settings["hooks"]
    assert isinstance(hooks, dict)
    matchers = [entry["matcher"] for entry in hooks["SessionStart"]]
    assert matchers == ["orca", "startup"]
    assert "--model" in args and orca not in args


def test_orca_settings_as_a_file_and_in_the_equals_form(tmp_path: Path, stand_in: Path) -> None:
    world = _world(tmp_path)
    orca_file = tmp_path / "orca.json"
    orca_file.write_text('{"extra": 2}', encoding="utf-8", newline="\n")
    for given in (["--settings", str(orca_file)], [f"--settings={orca_file}"]):
        args = _args(_start(world, stand_in, given))
        assert str(orca_file) not in args
        assert _settings_file(args)["extra"] == 2


def test_added_arguments_go_before_double_dash(tmp_path: Path, stand_in: Path) -> None:
    world = _world(tmp_path)
    args = _args(_start(world, stand_in, ["--a", "--", "--b", "prompt"]))
    assert args[-3:] == ["--", "--b", "prompt"]
    assert args.index("--plugin-dir") < args.index("--")
    assert args.index("--settings") < args.index("--")


@pytest.mark.parametrize(
    ("args", "handle"),
    [
        (["--version"], HANDLE),
        (["-p", "hi"], HANDLE),
        (["--print", "hi"], HANDLE),
        (["mcp", "list"], HANDLE),
        (["--model", "m"], None),
    ],
)
def test_these_starts_pass_straight_through_and_write_no_receipt(
    tmp_path: Path, stand_in: Path, args: list[str], handle: str | None
) -> None:
    world = _world(tmp_path)
    assert _args(_start(world, stand_in, args, handle=handle)) == args
    assert read_loadout_receipt(world.layout, world.worktree) is None


def test_a_chat_worker_handle_gets_the_loadout(tmp_path: Path, stand_in: Path) -> None:
    world = _world(tmp_path)
    args = _args(_start(world, stand_in, ["--model", "m"], handle="structworker_9"))
    assert "--settings" in args
    receipt = read_loadout_receipt(world.layout, world.worktree)
    assert receipt is not None and receipt.terminal_handle == "structworker_9"


def test_no_note_means_unchanged_arguments_and_no_receipt(tmp_path: Path, stand_in: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "workspace.yaml").write_text("{}\n", encoding="utf-8", newline="\n")
    layout = resolve(workspace=root)
    world = World(layout, root, LoadoutNote("x", "a" * 64, "k", "t"), tmp_path / "record.json")
    assert _args(_start(world, stand_in, ["--model", "m"])) == ["--model", "m"]
    assert read_loadout_receipt(layout, root) is None


def test_a_missing_snapshot_is_resolved_again_with_a_warning(tmp_path: Path, stand_in: Path) -> None:
    world = _world(tmp_path, snapshot=False)
    args = _args(_start(world, stand_in, ["--model", "m"]))
    assert "--settings" in args
    receipt = read_loadout_receipt(world.layout, world.worktree, token="tok-1")
    assert receipt is not None and receipt.outcome == "applied"
    assert any("was not found" in warning for warning in receipt.warnings)
    assert SECRET not in " ".join(receipt.warnings)


def test_a_broken_snapshot_is_treated_as_missing(tmp_path: Path, stand_in: Path) -> None:
    world = _world(tmp_path)
    (world.layout.cache_dir / "loadouts" / f"{world.note.snapshot_hash}.json").write_text("{", encoding="utf-8")
    args = _args(_start(world, stand_in, ["--model", "m"]))
    assert "--settings" in args
    receipt = read_loadout_receipt(world.layout, world.worktree)
    assert receipt is not None and receipt.outcome == "applied" and receipt.warnings


def test_no_snapshot_and_no_loadout_file_starts_plain_claude_and_records_why(tmp_path: Path, stand_in: Path) -> None:
    world = _world(tmp_path, snapshot=False)
    (world.layout.root / "loadouts" / "rev.md").unlink()
    assert _args(_start(world, stand_in, ["--model", "m"])) == ["--model", "m"]
    receipt = read_loadout_receipt(world.layout, world.worktree, token="tok-1")
    assert receipt is not None and receipt.outcome == "failed" and receipt.warnings


@pytest.mark.parametrize("kind", ["bad-json-text", "missing-file", "not-an-object-file"])
def test_unreadable_orca_settings_start_plain_claude_and_the_receipt_quotes_nothing(
    tmp_path: Path, stand_in: Path, kind: str
) -> None:
    world = _world(tmp_path)
    arrays = tmp_path / "arr.json"
    arrays.write_text(f'["{SECRET}"]', encoding="utf-8", newline="\n")
    value = {
        "bad-json-text": f'{{"k": "{SECRET}"',
        "missing-file": str(tmp_path / "missing" / SECRET),
        "not-an-object-file": str(arrays),
    }[kind]
    given = ["--settings", value]
    assert _args(_start(world, stand_in, given)) == given
    receipt = read_loadout_receipt(world.layout, world.worktree, token="tok-1")
    assert receipt is not None and receipt.outcome == "failed"
    assert SECRET not in json.dumps(receipt.warnings)
    for file in notes_dir(world.layout).iterdir():
        assert SECRET not in file.read_text(encoding="utf-8")


def test_a_settings_flag_without_a_value_fails_plainly(tmp_path: Path, stand_in: Path) -> None:
    world = _world(tmp_path)
    assert _args(_start(world, stand_in, ["--model", "m", "--settings"])) == ["--model", "m", "--settings"]
    receipt = read_loadout_receipt(world.layout, world.worktree)
    assert receipt is not None and receipt.outcome == "failed"


def test_a_note_that_cannot_be_read_starts_plain_claude_with_a_tokenless_failure_receipt(
    tmp_path: Path, stand_in: Path
) -> None:
    world = _world(tmp_path)
    next(notes_dir(world.layout).glob("*.note.json")).write_text("{", encoding="utf-8")
    assert _args(_start(world, stand_in, ["--model", "m"])) == ["--model", "m"]
    receipt = read_loadout_receipt(world.layout, world.worktree)
    assert receipt is not None and receipt.token is None and receipt.outcome == "failed"


def test_a_stale_receipt_of_an_earlier_note_is_never_taken_for_the_new_one(tmp_path: Path, stand_in: Path) -> None:
    world = _world(tmp_path)
    write_loadout_receipt(
        world.layout, world.worktree, LoadoutReceipt("tok-1", world.note.snapshot_hash, HANDLE, "applied", ())
    )
    newer = LoadoutNote(world.note.loadout, world.note.snapshot_hash, "work/x:execute", "tok-2")
    write_loadout_note(world.layout, world.worktree, newer)
    assert read_loadout_receipt(world.layout, world.worktree, token="tok-2") is None
    _start(world, stand_in, ["--model", "m"])
    assert read_loadout_receipt(world.layout, world.worktree, token="tok-2") is not None
    assert read_loadout_receipt(world.layout, world.worktree, token="tok-1") is None


@pytest.mark.parametrize("failure", ["ImportError('broken checkout')", "SyntaxError('bad module')"])
def test_a_broken_gw_import_starts_plain_claude_with_the_original_arguments(
    tmp_path: Path, stand_in: Path, failure: str
) -> None:
    world = _world(tmp_path)
    driver = (
        "import sys\n"
        "from gw_cli import claude_launch\n"
        f"class Broken:\n    def __getattr__(self, name):\n        raise {failure}\n"
        "sys.modules['gw_cli.claude_loadout'] = Broken()\n"
        "sys.exit(claude_launch.main(sys.argv[1:]))\n"
    )
    done = _run(
        world.worktree,
        [stand_in],
        ["--model", "m"],
        world.record,
        extra_env={"ORCA_TERMINAL_HANDLE": HANDLE},
        command=[sys.executable, "-c", driver],
    )
    assert done.returncode == 0
    assert json.loads(world.record.read_text(encoding="utf-8"))["args"] == ["--model", "m"]


# In-process runs of the same paths, so coverage sees them (a subprocess is not measured).


def _in_process(
    world: World, monkeypatch: pytest.MonkeyPatch, args: list[str], handle: str | None = HANDLE
) -> list[str]:
    monkeypatch.chdir(world.worktree)
    environ = {} if handle is None else {"ORCA_TERMINAL_HANDLE": handle}
    return claude_launch.apply_loadout(world.layout.root, args, environ)


def test_in_process_applied_and_failed_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _world(tmp_path)
    applied = _in_process(world, monkeypatch, ["--settings", '{"a": 1}', "--", "x"])
    assert "--plugin-dir" in applied and applied[-2:] == ["--", "x"]
    receipt = read_loadout_receipt(world.layout, world.worktree, token="tok-1")
    assert receipt is not None and receipt.outcome == "applied"
    for bad in (["--settings"], ["--settings", "{"], ["--settings", str(tmp_path / "nope")]):
        assert _in_process(world, monkeypatch, bad) == bad
        failed = read_loadout_receipt(world.layout, world.worktree, token="tok-1")
        assert failed is not None and failed.outcome == "failed"
    assert _in_process(world, monkeypatch, ["-p", "x"]) == ["-p", "x"]
    assert _in_process(world, monkeypatch, ["a"], handle=None) == ["a"]


def test_in_process_unresolvable_note_and_unusable_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = _world(tmp_path, snapshot=False)
    (world.layout.root / "loadouts" / "rev.md").unlink()
    assert _in_process(world, monkeypatch, ["a"]) == ["a"]
    failed = read_loadout_receipt(world.layout, world.worktree)
    assert failed is not None and failed.outcome == "failed"
    next(notes_dir(world.layout).glob("*.note.json")).write_text("{", encoding="utf-8")
    assert _in_process(world, monkeypatch, ["a"]) == ["a"]
    tokenless = read_loadout_receipt(world.layout, world.worktree)
    assert tokenless is not None and tokenless.token is None


def test_in_process_a_codex_loadout_is_refused_and_unexpected_errors_are_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path, loadout=LOADOUT.replace("agent: claude", "agent: codex").replace("output_style", "model"))
    assert _in_process(world, monkeypatch, ["a"]) == ["a"]
    receipt = read_loadout_receipt(world.layout, world.worktree)
    assert receipt is not None and receipt.outcome == "failed"

    def boom(*_args: object) -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(claude_loadout, "apply_note", boom)
    assert _in_process(world, monkeypatch, ["a"]) == ["a"]
    receipt = read_loadout_receipt(world.layout, world.worktree)
    assert receipt is not None and SECRET not in json.dumps(receipt.warnings)


def test_in_process_an_unwritable_receipt_does_not_stop_the_loadout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path)

    def refuse(*_args: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(claude_loadout, "write_loadout_receipt", refuse)
    assert "--settings" in _in_process(world, monkeypatch, ["a"])
    settings_dir = notes_dir(world.layout)
    monkeypatch.setattr(claude_loadout, "write_private_settings", refuse)
    assert _in_process(world, monkeypatch, ["a"]) == ["a"]
    assert settings_dir.exists()


def test_worker_handle_decisions() -> None:
    env = {"ORCA_TERMINAL_HANDLE": "h"}
    assert claude_launch.worker_handle(["--model", "m", "--", "-p"], env) == "h"
    assert claude_launch.worker_handle(["--print"], env) is None
    assert claude_launch.worker_handle(["plugin", "list"], env) is None
    assert claude_launch.worker_handle([], {}) is None
