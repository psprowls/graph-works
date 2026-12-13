"""A fresh dispatch whose loadout resolves differently from the plan's is refused before any placement."""

from __future__ import annotations

import pytest
from gw_kernel.workspace.loadouts import run_loadout_show
from gw_orchestrate import placing
from subagents_io.backend import BackendError
from test_orchestrate_dispatch import KEY, failure, fake_realize, record, run
from test_orchestrate_dispatch import env as base_env  # noqa: F401 - registered pytest fixture

TEXT = "---\nagent: claude\nmodel: opus\n---\n"


@pytest.fixture(name="env")
def loadout_env(request: pytest.FixtureRequest):
    env = request.getfixturevalue("base_env")
    layout, plan = env[0], env[1]
    folder = layout.root / "loadouts"
    folder.mkdir()
    (folder / "x.md").write_text(TEXT, encoding="utf-8", newline="\n")
    resolved = run_loadout_show(layout, "x").resolved
    assert resolved is not None
    plan["dispatches"][0]["loadout"] = {"name": "x", "content_hash": resolved.content_hash}
    return env


def _edit(env, text: str) -> None:
    (env[0].root / "loadouts" / "x.md").write_text(text, encoding="utf-8", newline="\n")


def test_an_unchanged_loadout_dispatches(env) -> None:
    assert run(env).ok


def test_a_plan_entry_without_a_loadout_is_not_checked(env) -> None:
    env[1]["dispatches"][0].pop("loadout")
    _edit(env, "---\nagent: claude\nmodel: haiku\n---\n")

    assert run(env).ok


def test_a_changed_loadout_asks_for_a_new_plan_before_placement_or_orca(env, monkeypatch) -> None:
    calls = fake_realize(monkeypatch, placing.Refused("occupied", "never reached"))
    _edit(env, "---\nagent: claude\nmodel: haiku\n---\n")

    result = run(env)

    failure(result, "encode", "plan-invalid")
    assert "replan" in result.failure.detail and "'x'" in result.failure.detail
    assert calls == [] and env[2].calls == [] and record(env) is None


def test_a_loadout_that_no_longer_resolves_asks_for_a_new_plan(env) -> None:
    (env[0].root / "loadouts" / "x.md").unlink()

    result = run(env)

    failure(result, "encode", "plan-invalid")
    assert "replan" in result.failure.detail and env[2].calls == []


@pytest.mark.parametrize(
    "bad", ["x", {"name": "x"}, {"name": 1, "content_hash": "a" * 64}, {"name": "x", "content_hash": "short"}]
)
def test_a_malformed_loadout_entry_is_plan_invalid(env, bad) -> None:
    env[1]["dispatches"][0]["loadout"] = bad

    failure(run(env), "validate", "plan-invalid")
    assert env[2].calls == []


def test_resuming_an_interrupted_attempt_does_not_repeat_the_check(env) -> None:
    env[2].fail["task_create"] = BackendError("down")
    failure(run(env), "create", "task-create-failed")
    env[2].fail.pop("task_create")
    _edit(env, "---\nagent: claude\nmodel: haiku\n---\n")

    result = run(env)

    assert result.status == "resumed", result.failure
    assert record(env).key == KEY
