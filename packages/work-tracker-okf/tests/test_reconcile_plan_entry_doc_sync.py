"""The plan-phase reconciliation route; the skill wording is pinned in `tests/guards/work-tracker-okf/`."""

from __future__ import annotations

from work_tracker_okf.workflow import RouteState, Transition, route


def test_the_route_is_what_the_skills_describe() -> None:
    result = route(RouteState(type="Feature", work_status="open", phase="plan", effort="medium", stale_spec=("x",)))
    assert result.on_complete == Transition(phase="plan", stamp_baseline=True)
