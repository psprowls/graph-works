"""The core launch encoder against the plugin's actual Claude dispatch-prompt guard."""

from __future__ import annotations

import runpy

import pytest
from guard_paths import REPO
from gw_orchestrate.dispatch import encode_launch_envelope

KEY = "gw-execute-x-1a2b"


@pytest.mark.parametrize("worktree_path", [None, "/a path"])
def test_core_v2_encoder_reaches_actual_claude_hook(worktree_path):
    guard = runpy.run_path(str(REPO / "plugins/gw/tests/hooks/test-dispatch-prompt-guard.py"))
    case = guard["GuardTest"]()
    case.setUp()
    try:
        full = guard["PREAMBLE"] + encode_launch_envelope(
            key=KEY,
            agent="claude",
            model="opus",
            reasoning_effort=None,
            placement_argv=["--worktree", "path:/a path"],
            mode="attend",
            worktree_path=worktree_path,
            prompt="Return café and the exact result.\n",
        )
        case.data["result"]["preamble"] = full
        assert case.run_guard(full) is None
        case.assert_recovery(case.run_guard(full[:1016]), full)
        case.assert_recovery(case.run_guard(full[:-10]), full)
        case.assert_calls(3)
    finally:
        case.doCleanups()
