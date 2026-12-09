"""The path and artifact reports behind `gw work next` (design §3.4, D-015).

The end-to-end payload cases live in gw-wire's `tests/work_seams/test_next_path_report_payload.py`.
"""

from __future__ import annotations

import pytest


@pytest.mark.parametrize(
    "kind, phase, effort, stages, current, following",
    [
        ("Feature", None, "medium", ("design", "plan", "execute", "finish"), "design", "plan"),
        ("Bug", "design", "small", ("design", "execute", "finish"), "design", "execute"),
        ("Bug", "plan", "small", ("design", "execute", "finish"), "plan", None),
        ("Feature", "finish", "medium", ("design", "plan", "execute", "finish"), "finish", None),
        ("Bug", "design", None, None, "design", None),
        ("TestGap", None, None, None, None, None),
    ],
)
def test_path_report_unit(kind, phase, effort, stages, current, following, tmp_path):
    from gw_work.path_report import artifact_reports, path_report
    from work_tracker_okf.pipeline import PACKAGED_DEFINITION
    from work_tracker_okf.workflow import RouteState, route

    state = RouteState(type=kind, work_status="open", phase=phase, effort=effort)
    report = path_report(state, route(state), PACKAGED_DEFINITION)
    assert report is not None
    assert (report.stages, report.current, report.next) == (stages, current, following)
    artifacts = artifact_reports(tmp_path, "work/a", PACKAGED_DEFINITION, report)
    assert len(artifacts) == 3
    if kind == "TestGap":
        assert {c.stages for c in report.candidates} == {("plan", "execute", "finish"), ("execute", "finish")}
        assert [a.stage for a in artifacts if a.on_path] == ["execute"]
    if kind == "Bug" and effort is None:
        assert [a.stage for a in artifacts if a.on_path] == ["design", "execute"]


@pytest.mark.parametrize("phase, status", [("done", "resolved"), ("done", "open"), ("bogus", "open")])
def test_suppressed_report_unit(phase, status, tmp_path):
    from gw_work.path_report import artifact_reports, path_report
    from work_tracker_okf.pipeline import PACKAGED_DEFINITION
    from work_tracker_okf.workflow import RouteState, route

    state = RouteState(type="Feature", work_status=status, phase=phase)
    report = path_report(state, route(state), PACKAGED_DEFINITION)
    assert report is None
    assert artifact_reports(tmp_path, "work/a", PACKAGED_DEFINITION, report) == ()


def test_artifact_files_and_empty_candidates_unit(tmp_path):
    from dataclasses import replace

    from gw_work.path_report import PathReport, artifact_reports
    from work_tracker_okf.pipeline import PACKAGED_DEFINITION, ArtifactSpec

    definition = replace(PACKAGED_DEFINITION, artifacts={"design": ArtifactSpec("design", "spec.md", "design", True)})
    target = tmp_path / "work/a/references/spec.md"
    target.parent.mkdir(parents=True)
    report = PathReport(None, None, None, None, ())
    missing = artifact_reports(tmp_path, "work/a", definition, report)[0]
    assert (missing.file, missing.path, missing.exists, missing.on_path) == ("spec.md", target, False, False)
    target.mkdir()
    assert artifact_reports(tmp_path, "work/a", definition, report)[0].exists is False
    target.rmdir()
    target.write_text("# Spec\n", encoding="utf-8", newline="\n")
    assert artifact_reports(tmp_path, "work/a", definition, report)[0].exists is True
