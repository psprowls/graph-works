"""How a park- or skip-shaped hold renders.

The reconciling-spec quote of the question shape is pinned in `tests/guards/work-tracker-okf/`.
"""

from __future__ import annotations

from work_tracker_okf.decisions import HoldFact
from work_tracker_okf.workflow import hold_blocker, hold_reason


def test_hold_blocker_and_reason_render_correctly_for_a_park_shape():
    hold = HoldFact(path="<work-path>", decision_id="D-nnn", shape="park", phase="finish")
    assert "(park)" in hold_blocker(hold)
    assert "answer via" in hold_blocker(hold)
    assert "(park at finish)" in hold_reason(hold, "finish")


def test_hold_blocker_and_reason_render_correctly_for_a_skip_shape():
    hold = HoldFact(path="<work-path>", decision_id="D-nnn", shape="skip", phase="entry")
    assert "(skip)" in hold_blocker(hold)
    assert "(skip at entry)" in hold_reason(hold, "entry")
