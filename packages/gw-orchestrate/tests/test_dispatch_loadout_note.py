"""Dispatch leaves, replaces and removes the loadout note for a worktree, against the fake Orca port."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from gw_kernel.workspace import loadout_notes as notes
from gw_kernel.workspace.loadouts import run_loadout_show
from gw_orchestrate import dispatch as d
from gw_orchestrate import dispatch_record as dr
from gw_orchestrate import loadout_delivery as ld
from gw_pipeline.placement import NullNotifier
from test_orchestrate_dispatch import KEY, TODAY, failure, record, rewrite, run
from test_orchestrate_dispatch import env as base_env  # noqa: F401 - registered pytest fixture

SECRET = "s3cr3t-value-XYZ"
CLAUDE = f"---\nagent: claude\nmodel: opus\nenv:\n  API_TOKEN: {SECRET}\noutput_style: Explanatory\n---\n"
CODEX = "---\nagent: codex\nmodel: gpt\n---\n"
_MUTATIONS = {"task_create", "task_update", "worker_start", "worktree_set_status", "terminal_send_enter"}


def _write(layout, name: str, text: str) -> str:
    folder = layout.root / "loadouts"
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.md").write_text(text, encoding="utf-8", newline="\n")
    resolved = run_loadout_show(layout, name).resolved
    assert resolved is not None
    return resolved.content_hash


@pytest.fixture(name="env")
def loadout_env(request: pytest.FixtureRequest):
    env = request.getfixturevalue("base_env")
    layout, plan = env[0], env[1]
    plan["dispatches"][0]["loadout"] = {"name": "x", "content_hash": _write(layout, "x", CLAUDE)}
    return env


def note(env):
    return notes.read_loadout_note(env[0], env[4])


def other_key_entry(env, key: str = "gw-execute-x-9999"):
    return {**env[1]["dispatches"][0], "key": key}


def test_the_note_exists_before_the_task_is_created_and_the_journal_names_it(env, monkeypatch) -> None:
    seen: list[object] = []
    create = env[2].task_create

    def spying(*args, **kwargs):
        seen.append(note(env))
        return create(*args, **kwargs)

    monkeypatch.setattr(env[2], "task_create", spying)

    result = run(env)

    assert result.ok, result.failure
    written = note(env)
    assert seen == [written] and written is not None
    assert (written.loadout, written.dispatch_key) == ("x", KEY)
    journal = ld.journaled_loadout(record(env).attempts[-1])
    assert journal == {
        "name": "x",
        "content_hash": env[1]["dispatches"][0]["loadout"]["content_hash"],
        "token": written.token,
        "note": True,
    }
    assert written.snapshot_hash == journal["content_hash"]


def test_no_env_value_reaches_the_journal_the_note_the_result_or_the_task(env) -> None:
    result = run(env)

    assert result.ok
    path = dr.record_file(env[0], "work/x", KEY)
    texts = [path.read_text(encoding="utf-8"), repr(result), repr(env[2].calls)]
    texts += [p.read_text(encoding="utf-8") for p in notes.notes_dir(env[0]).glob("*.note.json")]
    assert all(SECRET not in text for text in texts)


def test_the_next_dispatch_into_the_worktree_replaces_the_note(env) -> None:
    assert run(env).ok
    first = note(env)
    other = other_key_entry(env)
    env[1]["dispatches"].append(other)
    env[2].start["dispatch_id"] = "ctx_2"
    for worker in env[2].workers:
        worker["state"] = "succeeded"

    again = d.run_dispatch(
        env[0],
        other["key"],
        plan=env[1],
        run_id="run_1",
        port=env[2],
        notifier=NullNotifier(),
        today=TODAY,
        clock=lambda: datetime(2026, 9, 26, tzinfo=UTC),
        sleep=lambda _: None,
    )

    assert again.ok, again.failure
    second = note(env)
    assert second is not None and first is not None
    assert (second.dispatch_key, second.token) != (first.dispatch_key, first.token)


def test_a_dispatch_with_no_loadout_removes_the_note_and_the_journal_has_no_loadout(env) -> None:
    notes.write_loadout_note(env[0], env[4], notes.LoadoutNote("old", "a" * 64, "other-key", "t" * 32))
    notes.write_loadout_receipt(env[0], env[4], notes.LoadoutReceipt("t" * 32, None, "h", notes.APPLIED))
    env[1]["dispatches"][0]["loadout"] = None

    result = run(env)

    assert result.ok
    assert note(env) is None
    assert notes.read_loadout_receipt(env[0], env[4]) is None
    assert ld.journaled_loadout(record(env).attempts[-1]) is None


def test_a_call_that_finds_an_existing_task_neither_writes_nor_removes_a_note(env) -> None:
    kept = notes.LoadoutNote("old", "a" * 64, "other-key", "t" * 32)
    notes.write_loadout_note(env[0], env[4], kept)
    env[2].tasks.append({"id": "task_9", "title": KEY, "display_name": "d", "status": "pending", "spec": ""})

    result = run(env)

    assert result.status == "existing"
    assert note(env) == kept


def test_an_interrupted_attempt_that_resumes_keeps_the_token_it_journaled(env) -> None:
    from subagents_io.backend import BackendError

    env[2].fail["task_create"] = BackendError("down")
    failure(run(env), "create", "task-create-failed")
    before = note(env)
    env[2].fail.pop("task_create")

    result = run(env)

    assert result.ok and result.status == "resumed"
    assert note(env) == before
    assert ld.journaled_loadout(record(env).attempts[-1])["token"] == before.token


def test_a_failed_write_stops_dispatch_with_nothing_journaled_and_no_state_changing_call(env, monkeypatch) -> None:
    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ld, "write_loadout_note", broken)

    result = run(env)

    failure(result, "encode", "loadout-failed")
    assert "disk full" in result.failure.detail
    assert record(env) is None
    assert not _MUTATIONS & set(env[2].names())


def test_a_dispatch_with_no_loadout_proceeds_when_the_notes_folder_cannot_exist(env) -> None:
    env[1]["dispatches"][0]["loadout"] = None
    folder = notes.notes_dir(env[0])
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("not a folder", encoding="utf-8", newline="\n")

    result = run(env)

    assert result.ok, result.failure
    assert result.loadout is None


def test_a_note_that_exists_and_cannot_be_deleted_stops_a_dispatch_with_no_loadout(env) -> None:
    env[1]["dispatches"][0]["loadout"] = None
    path = notes.write_loadout_note(env[0], env[4], notes.LoadoutNote("old", "a" * 64, "other-key", "t" * 32))
    path.unlink()
    path.mkdir()

    failure(run(env), "encode", "loadout-failed")
    assert record(env) is None and not _MUTATIONS & set(env[2].names())


def test_a_failed_removal_stops_dispatch_too(env, monkeypatch) -> None:
    env[1]["dispatches"][0]["loadout"] = None

    def broken(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(ld, "remove_loadout_note", broken)

    failure(run(env), "encode", "loadout-failed")
    assert record(env) is None and not _MUTATIONS & set(env[2].names())


def test_a_codex_worker_gets_no_note_warns_and_clears_an_earlier_one(env) -> None:
    layout = env[0]
    env[1]["dispatches"][0]["agent"] = "codex"
    env[1]["dispatches"][0]["loadout"] = {"name": "c", "content_hash": _write(layout, "c", CODEX + "")}
    notes.write_loadout_note(layout, env[4], notes.LoadoutNote("old", "a" * 64, "other-key", "t" * 32))

    result = run(env)

    assert result.ok, result.failure
    assert note(env) is None
    journal = ld.journaled_loadout(record(env).attempts[-1])
    assert journal["token"] is None and journal["note"] is False


def test_the_dropped_parts_are_warnings_in_the_result(env, monkeypatch) -> None:
    monkeypatch.setattr(ld, "workspace_reaches", lambda *_: False)
    notes.write_loadout_note(env[0], env[4], notes.LoadoutNote("old", "a" * 64, "other-key", "t" * 32))

    result = run(env)

    assert result.ok and note(env) is None
    joined = "\n".join(result.placement.notes)
    assert "env is dropped" in joined and "output_style is dropped" in joined
    assert SECRET not in joined


def test_no_note_is_written_for_an_item_with_no_code_placement(env) -> None:
    layout = env[0]
    env[1]["dispatches"][0]["placement"] = None
    env[2].worktrees["id:wt1"] = {**env[2].worktrees["id:wt1"], "path": str(layout.root), "branch": None}

    result = run(env)

    assert result.ok, result.failure
    assert notes.read_loadout_note(layout, layout.root) is None
    assert any("workspace root" in n for n in result.placement.notes)
    assert ld.journaled_loadout(record(env).attempts[-1])["note"] is False


def test_a_loadout_that_changed_since_the_plan_writes_nothing(env) -> None:
    _write(env[0], "x", CODEX)

    failure(run(env), "encode", "plan-invalid")
    assert note(env) is None and record(env) is None


def test_attempts_journaled_before_loadouts_still_load_and_resume(env) -> None:
    env[1]["dispatches"][0]["loadout"] = None
    assert run(env).ok
    assert "loadout" not in record(env).attempts[-1].steps["encode"].result
    again = run(env)
    assert again.status == "existing" or again.ok


def test_a_malformed_journaled_loadout_is_a_record_error(env) -> None:
    assert run(env).ok
    rewrite(env, lambda p: p["attempts"][-1]["steps"]["encode"]["result"].update(loadout={"name": "x"}))

    failure(run(env), "validate", "record-invalid", "task_1", "ctx_1")


# --- retry-of: a retried attempt never leaves a note describing the wrong loadout ---


def _retry(env):
    env[2].start["dispatch_id"] = "ctx_2"
    return run(env, retry_of="ctx_1")


def test_a_retry_rewrites_the_note_from_the_snapshot_with_a_new_token_even_after_the_file_changed(env) -> None:
    assert run(env).ok
    first = note(env)
    _write(env[0], "x", CODEX)

    result = _retry(env)

    assert result.ok, result.failure
    again = note(env)
    assert again is not None and first is not None
    assert (again.loadout, again.snapshot_hash) == (first.loadout, first.snapshot_hash)
    assert again.token != first.token
    retried = ld.journaled_loadout(record(env).attempts[-1])
    assert retried["token"] == again.token and retried["content_hash"] == first.snapshot_hash
    # The Task's delivery receipt token is kept.
    encoded = record(env).attempts[-1].steps["encode"].result
    assert encoded["receipt"] == record(env).attempts[0].steps["encode"].result["receipt"]


def test_a_retry_with_the_snapshot_gone_resolves_the_file_again_and_warns(env) -> None:
    assert run(env).ok
    for path in (env[0].cache_dir / "loadouts").glob("*.json"):
        path.unlink()

    result = _retry(env)

    assert result.ok, result.failure
    assert any("launch snapshot" in n for n in result.placement.notes)
    assert note(env) is not None


def test_a_retry_of_an_attempt_with_no_loadout_removes_a_stale_note(env) -> None:
    env[1]["dispatches"][0]["loadout"] = None
    assert run(env).ok
    notes.write_loadout_note(env[0], env[4], notes.LoadoutNote("other", "a" * 64, "other-key", "t" * 32))

    result = _retry(env)

    assert result.ok and note(env) is None


def test_a_retry_whose_note_cannot_be_written_stops_with_nothing_journaled(env, monkeypatch) -> None:
    assert run(env).ok
    before = record(env)
    monkeypatch.setattr(ld, "write_loadout_note", lambda *_: (_ for _ in ()).throw(OSError("full")))

    result = _retry(env)

    failure(result, "encode", "loadout-failed", "task_1", None)
    assert record(env) == before


def test_a_retry_of_a_retry_uses_the_same_snapshot_with_another_new_token(env) -> None:
    assert run(env).ok
    first = note(env)
    _write(env[0], "x", CODEX)
    assert _retry(env).ok
    second = note(env)
    _write(env[0], "x", CLAUDE + "\nsecond edit\n")
    env[2].start["dispatch_id"] = "ctx_3"
    third = run(env, retry_of="ctx_2")

    assert third.ok, third.failure
    latest = note(env)
    assert first is not None and second is not None and latest is not None
    assert (latest.loadout, latest.snapshot_hash) == (first.loadout, first.snapshot_hash)
    assert len({first.token, second.token, latest.token}) == 3
    assert ld.journaled_loadout(record(env).attempts[-1])["token"] == latest.token


def test_a_retry_with_the_snapshot_gone_journals_the_new_hash(env) -> None:
    assert run(env).ok
    old = ld.journaled_loadout(record(env).attempts[-1])["content_hash"]
    new = _write(env[0], "x", CLAUDE.replace("opus", "sonnet"))
    assert new != old
    for path in (env[0].cache_dir / "loadouts").glob("*.json"):
        path.unlink()

    result = _retry(env)

    assert result.ok, result.failure
    assert ld.journaled_loadout(record(env).attempts[-1])["content_hash"] == new
    assert note(env).snapshot_hash == new
    assert any("launch snapshot" in n for n in result.placement.notes)


def test_a_retry_whose_loadout_cannot_be_resolved_is_refused_before_any_relaunch(env) -> None:
    assert run(env).ok
    before = record(env)
    mutations = len([n for n in env[2].names() if n in _MUTATIONS])
    for path in (env[0].cache_dir / "loadouts").glob("*.json"):
        path.unlink()
    (env[0].root / "loadouts" / "x.md").unlink()

    result = _retry(env)

    failure(result, "encode", "loadout-failed", "task_1", None)
    assert "x" in result.failure.detail
    assert record(env) == before
    assert len([n for n in env[2].names() if n in _MUTATIONS]) == mutations


def test_retrying_an_attempt_journaled_before_loadouts_works_and_removes_the_note(env) -> None:
    assert run(env).ok
    rewrite(env, lambda p: p["attempts"][-1]["steps"]["encode"]["result"].pop("loadout"))
    assert note(env) is not None

    result = _retry(env)

    assert result.ok, result.failure
    assert note(env) is None
    assert ld.journaled_loadout(record(env).attempts[-1]) is None


# --- reroute: a fresh launch that reads the loadout file again ---


def _rerouted(env, overrides: dr.Overrides) -> None:
    from test_orchestrate_dispatch import reroute

    reroute(env, overrides)


def test_a_reroute_that_changes_model_and_effort_keeps_the_rest_of_the_loadout(env) -> None:
    _rerouted(env, dr.Overrides(model="sonnet", effort="high"))

    result = run(env)

    assert result.ok, result.failure
    envelope = record(env).attempts[-1].envelope
    assert (envelope["agent"], envelope["model"], envelope["reasoning_effort"]) == ("claude", "sonnet", "high")
    written = note(env)
    assert written is not None and written.loadout == "x"
    journal = ld.journaled_loadout(record(env).attempts[-1])
    assert journal["content_hash"] == env[1]["dispatches"][0]["loadout"]["content_hash"]
    assert journal["token"] == written.token


def test_a_reroute_naming_the_same_agent_keeps_the_loadout(env) -> None:
    _rerouted(env, dr.Overrides(agent="claude"))

    result = run(env)

    assert result.ok, result.failure
    assert note(env) is not None
    assert ld.journaled_loadout(record(env).attempts[-1])["note"] is True
    assert not any("dropped" in n and "reroute" in n for n in result.placement.notes)


def test_a_reroute_to_another_agent_drops_the_loadout_removes_the_note_and_says_so(env) -> None:
    notes.write_loadout_note(env[0], env[4], notes.LoadoutNote("old", "a" * 64, "other-key", "t" * 32))
    _rerouted(env, dr.Overrides(agent="codex"))

    result = run(env)

    assert result.ok, result.failure
    assert note(env) is None
    assert ld.journaled_loadout(record(env).attempts[-1]) is None
    joined = "\n".join(result.placement.notes)
    assert "loadout 'x'" in joined and "codex" in joined and "dropped" in joined


def test_a_dropped_loadout_does_not_refuse_when_its_file_changed_or_vanished(env) -> None:
    _write(env[0], "x", CODEX)
    (env[0].root / "loadouts" / "x.md").unlink()
    _rerouted(env, dr.Overrides(agent="codex"))

    result = run(env)

    assert result.ok, result.failure
    assert note(env) is None


def test_a_reroute_that_keeps_the_loadout_still_refuses_a_changed_file_until_replanned(env) -> None:
    _rerouted(env, dr.Overrides(model="sonnet"))
    _write(env[0], "x", CODEX)

    failure(run(env), "encode", "plan-invalid")
    assert note(env) is None and not _MUTATIONS & set(env[2].names())


def test_a_retry_after_a_dropping_reroute_leaves_no_note(env) -> None:
    _rerouted(env, dr.Overrides(agent="codex"))
    assert run(env).ok

    env[2].start["dispatch_id"] = "ctx_2"
    result = run(env, retry_of="ctx_1")

    assert result.ok, result.failure
    assert note(env) is None
