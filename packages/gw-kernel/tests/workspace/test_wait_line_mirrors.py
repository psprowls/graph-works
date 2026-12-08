"""The wait line's own wording; its plugin mirrors are checked in `tests/guards/gw-kernel/`."""

from __future__ import annotations

from gw_kernel.workspace.pipeline import WAIT_LINE


def test_subagent_waits_use_the_heartbeat_window() -> None:
    assert "Wait on subagents the same way" not in WAIT_LINE
    assert "at a 300000 ms timeout" in WAIT_LINE
