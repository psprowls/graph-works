"""One guidance packet per stage: the kept selection, the log, and the packet file's writes."""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import pytest
from gw_kernel import apply_init, plan_init
from gw_pipeline.guidance import assembly, record
from gw_work import commands as work
from gw_work.commands import GuidanceRequest

TODAY = date(2026, 9, 25)
ITEM = "work/feature-a"
DESIGN = f"{ITEM}/references/01-design.md"
PLAN = f"{ITEM}/references/02-plan.md"
WALK = "The walker parses tokens from source files."
ANSWERED = "# Decisions\n\n## D-001 — Which?\nstatus: answered\n\n**Answer:** This one.\n"


def _layout(tmp_path: Path, *, guidance: str = "true"):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    layout = apply_init(plan_init(repo / ".works", today=TODAY, topic="Next")).layout
    (layout.bundle_dir / "work").mkdir(parents=True, exist_ok=True)
    workflow = layout.root / "workflow.yaml"
    workflow.write_text(
        f"workflow:\n  guidance: {{enabled: {guidance}}}\n" + workflow.read_text(encoding="utf-8"),
        encoding="utf-8",
        newline="\n",
    )
    return layout


def _item(layout, *, phase: str = "plan", title: str = "Walker", design: str | None = WALK) -> None:
    page = layout.bundle_dir / f"{ITEM}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    sources = f"sources:\n- id: design\n  resource: /{DESIGN}\n" if design is not None else ""
    page.write_text(
        f"---\ntype: Feature\ntitle: {title}\ndescription: d\nstatus: stable\nwork_status: open\n"
        f"phase: {phase}\neffort: medium\nopened: 2026-08-01\nupdated: 2026-08-01\n{sources}"
        "affects:\n- packages/a\n---\n\n## Summary\nd\n\n## Plan\n\n"
        "| Action | Done when | Rationale |\n| --- | --- | --- |\n",
        encoding="utf-8",
        newline="\n",
    )
    if design is not None:
        _text(layout, DESIGN, design)


def _text(layout, member: str, text: str) -> None:
    path = layout.bundle_dir / member
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _claims(layout, *claims: tuple[str, str]) -> None:
    body = "".join(f"  - id: {cid}\n    claim: {text}\n    about: [pkg:o/repo/a]\n" for cid, text in claims)
    _text(
        layout,
        "explanations/walker.md",
        f"---\ntype: Explanation\ntitle: Overview\nstatus: stable\nclaims:\n{body}---\n\n# O\n",
    )


def _ledger(layout) -> None:
    _text(layout, f"{ITEM}/references/00-decisions.md", ANSWERED)


def _next(layout, target=None, *, refresh: bool = False, dry_run: bool = False):
    request = GuidanceRequest("auto" if target is None else target, refresh=refresh)
    return work.run_next(layout, ITEM, dry_run=dry_run, guidance=request)


def _record_file(layout, phase: str = "plan") -> Path:
    return layout.cache_dir / "guidance" / "records" / "work" / "feature-a" / f"{phase}.json"


def _log(layout) -> list[dict[str, object]]:
    path = layout.cache_dir / "guidance" / "log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _ids(result) -> list[str]:
    return [entry.id for entry in result.guidance.entries]


def _packet(layout, phase: str = "plan") -> Path:
    return layout.bundle_dir / ITEM / "references" / f"guidance-{phase}.md"


def _world(tmp_path: Path, phase: str = "plan"):
    layout = _layout(tmp_path)
    _item(layout, phase=phase)
    _claims(layout, ("C1", "The walker parses tokens."), ("C2", "Unrelated cheese."))
    return layout


# -- reuse ---------------------------------------------------------------------


@pytest.mark.parametrize("phase", ["plan", "execute"])
def test_the_first_run_computes_and_keeps_the_selection(tmp_path: Path, phase: str) -> None:
    layout = _world(tmp_path, phase)
    result = _next(layout)
    assert _ids(result) == ["C1"]
    assert result.guidance.reused is False and result.guidance.judged is False
    kept = record.read_record(_record_file(layout, phase))
    assert kept is not None and [e.id for e in kept.admitted] == ["C1"]
    assert [(c.id, c.admitted, c.jev_score) for c in kept.candidates] == [("C1", True, None), ("C2", False, None)]
    assert kept.mode == "offline" and kept.selector_version == record.GUIDANCE_SELECTOR_VERSION
    (line,) = _log(layout)
    assert (line["item_path"], line["phase"], line["mode"], line["judged"]) == (ITEM, phase, "offline", False)
    assert (line["judge_latency_ms"], line["judge_failure"]) == (None, False)
    assert [entry["id"] for entry in line["admitted"]] == ["C1"]  # type: ignore[union-attr]
    assert line["query_hash"] == kept.query_hash


def test_a_second_run_reuses_the_record_and_logs_nothing(tmp_path: Path) -> None:
    layout = _world(tmp_path)
    first = _next(layout)
    # The wiki changes: the admitted claim is edited and a new matching one added.
    _claims(layout, ("C1", "Edited cheese text."), ("C3", "The walker parses tokens from source files fast."))
    second = _next(layout)
    assert second.guidance.reused is True and second.guidance.judged is False
    assert second.guidance.selection is None
    assert _ids(second) == ["C1"]
    assert second.guidance.rendered == first.guidance.rendered
    assert "- The walker parses tokens. ([Overview](/explanations/walker.md), C1)" in second.guidance.rendered
    assert len(_log(layout)) == 1


def test_a_reused_selection_survives_its_claim_being_deleted(tmp_path: Path) -> None:
    layout = _world(tmp_path)
    _next(layout)
    (layout.bundle_dir / "explanations" / "walker.md").unlink()
    again = _next(layout)
    assert again.guidance.reused is True and _ids(again) == ["C1"]


def test_an_empty_selection_is_kept_and_reused(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _item(layout)
    _ledger(layout)
    _claims(layout, ("C2", "Unrelated cheese."))
    first = _next(layout)
    assert first.guidance.reused is False and _ids(first) == ["D-001"]
    kept = record.read_record(_record_file(layout))
    assert kept is not None and kept.admitted == ()
    second = _next(layout)
    assert second.guidance.reused is True and _ids(second) == ["D-001"]
    assert first.guidance_file == second.guidance_file == _packet(layout)
    assert len(_log(layout)) == 1


@pytest.mark.parametrize(
    "change",
    ["design", "plan", "title", "affects"],
)
def test_a_changed_stage_query_recomputes_and_overwrites(tmp_path: Path, change: str) -> None:
    layout = _world(tmp_path, "execute")
    page = layout.bundle_dir / f"{ITEM}.md"
    page.write_text(
        page.read_text(encoding="utf-8").replace("affects:", f"- id: plan\n  resource: /{PLAN}\naffects:", 1),
        encoding="utf-8",
        newline="\n",
    )
    _text(layout, PLAN, "Touch `packages/a/walker.py`.")
    _next(layout)
    before = record.read_record(_record_file(layout, "execute"))
    if change == "design":
        _text(layout, DESIGN, WALK + " More words.")
    elif change == "plan":
        _text(layout, PLAN, "Touch `packages/a/other.py`.")
    elif change == "title":
        page.write_text(
            page.read_text(encoding="utf-8").replace("title: Walker", "title: Walker two"), encoding="utf-8"
        )
    else:
        page.write_text(page.read_text(encoding="utf-8").replace("- packages/a\n", "- packages/b\n"), encoding="utf-8")
    again = _next(layout)
    after = record.read_record(_record_file(layout, "execute"))
    assert again.guidance.reused is False
    assert before is not None and after is not None and before.query_hash != after.query_hash
    assert len(_log(layout)) == 2


def test_a_bumped_selector_version_recomputes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _world(tmp_path)
    _next(layout)
    monkeypatch.setattr(record, "GUIDANCE_SELECTOR_VERSION", record.GUIDANCE_SELECTOR_VERSION + 1)
    monkeypatch.setattr(assembly, "GUIDANCE_SELECTOR_VERSION", record.GUIDANCE_SELECTOR_VERSION)
    again = _next(layout)
    assert again.guidance.reused is False and len(_log(layout)) == 2
    kept = record.read_record(_record_file(layout))
    assert kept is not None and kept.selector_version == record.GUIDANCE_SELECTOR_VERSION


def test_dry_runs_and_skipped_writes_use_the_same_record(tmp_path: Path) -> None:
    layout = _world(tmp_path)
    dry = work.run_next(layout, ITEM, dry_run=True, guidance=GuidanceRequest(None))
    assert dry.guidance.reused is False and dry.guidance_file is None
    assert _record_file(layout).exists() and len(_log(layout)) == 1
    normal = _next(layout)
    assert normal.guidance.reused is True and len(_log(layout)) == 1


# -- refresh -------------------------------------------------------------------


def test_refresh_recomputes_logs_and_overwrites(tmp_path: Path) -> None:
    layout = _world(tmp_path)
    _next(layout)
    _claims(layout, ("C1", "Unrelated cheese."), ("C3", "The walker parses tokens from source."))
    again = _next(layout, refresh=True)
    assert again.guidance.reused is False and _ids(again) == ["C3"]
    kept = record.read_record(_record_file(layout))
    assert kept is not None and [e.id for e in kept.admitted] == ["C3"]
    assert len(_log(layout)) == 2


@pytest.mark.parametrize("phase", ["design", "finish"])
def test_design_and_finish_keep_nothing_and_ignore_refresh(tmp_path: Path, phase: str) -> None:
    layout = _world(tmp_path, phase)
    _ledger(layout)
    for refresh in (False, True):
        result = _next(layout, refresh=refresh)
        if result.guidance is None:  # finish may be blocked before dispatch
            continue
        assert result.guidance.reused is None and result.guidance.judged is None
    assert not (layout.cache_dir / "guidance").exists()


def test_refresh_does_nothing_while_guidance_is_off(tmp_path: Path) -> None:
    layout = _layout(tmp_path, guidance="false")
    _item(layout)
    result = _next(layout, refresh=True)
    assert result.guidance is not None and result.guidance.reused is None
    assert not (layout.cache_dir / "guidance").exists()


# -- damaged records -----------------------------------------------------------


def test_a_missing_record_recomputes_silently(tmp_path: Path) -> None:
    layout = _world(tmp_path)
    _next(layout)
    _record_file(layout).unlink()
    again = _next(layout)
    assert again.guidance.reused is False and again.guidance.warnings == ()


@pytest.mark.parametrize(
    "damage",
    [
        lambda raw: "{not json",
        lambda raw: json.dumps({**raw, "record_schema_version": 99}),
        lambda raw: json.dumps({k: v for k, v in raw.items() if k != "query_hash"}),
    ],
    ids=["bad-json", "unknown-version", "missing-field"],
)
def test_a_malformed_record_recomputes_overwrites_and_warns_once(tmp_path: Path, damage) -> None:
    layout = _world(tmp_path)
    _next(layout)
    path = _record_file(layout)
    path.write_text(damage(json.loads(path.read_text(encoding="utf-8"))), encoding="utf-8")
    again = _next(layout)
    assert again.guidance.reused is False
    (warning,) = again.guidance.warnings
    assert warning.startswith(f"guidance record {path} unusable (")
    assert record.read_record(path) is not None
    third = _next(layout)
    assert third.guidance.reused is True and third.guidance.warnings == ()


def test_record_and_log_write_failures_are_warnings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _world(tmp_path)

    def boom(*args: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(assembly, "write_record", boom)
    monkeypatch.setattr(assembly, "append_log", boom)
    result = _next(layout)
    assert _ids(result) == ["C1"]
    assert [w.split(":")[0] for w in result.guidance.warnings] == [
        "guidance record not written",
        "guidance log not appended",
    ]


# -- the packet file -----------------------------------------------------------


def test_an_unchanged_packet_is_not_rewritten(tmp_path: Path) -> None:
    layout = _world(tmp_path)
    _ledger(layout)
    _next(layout)
    packet = _packet(layout)
    os.utime(packet, (1_000_000, 1_000_000))
    again = _next(layout)
    assert again.guidance_file == packet
    assert packet.stat().st_mtime == 1_000_000


def test_a_ledger_decision_added_mid_stage_rewrites_the_packet(tmp_path: Path) -> None:
    layout = _world(tmp_path)
    _next(layout)
    packet = _packet(layout)
    os.utime(packet, (1_000_000, 1_000_000))
    _ledger(layout)
    again = _next(layout)
    assert again.guidance.reused is True and _ids(again) == ["D-001", "C1"]
    assert packet.stat().st_mtime != 1_000_000
    assert "D-001" in packet.read_text(encoding="utf-8")


def test_an_empty_packet_removes_a_stale_default_file(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _item(layout)
    _claims(layout, ("C2", "Unrelated cheese."))
    _text(layout, f"{ITEM}/references/guidance-plan.md", "stale\n")
    result = _next(layout)
    assert result.guidance.entries == () and result.guidance_file is None
    assert not _packet(layout).exists()


def test_an_empty_packet_leaves_an_explicit_file(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    _item(layout)
    target = tmp_path / "mine.md"
    target.write_text("keep\n", encoding="utf-8")
    result = _next(layout, target)
    assert result.guidance.entries == () and result.guidance_file is None
    assert target.read_text(encoding="utf-8") == "keep\n"


def test_guidance_off_leaves_an_earlier_file(tmp_path: Path) -> None:
    layout = _layout(tmp_path, guidance="false")
    _item(layout)
    _text(layout, f"{ITEM}/references/guidance-plan.md", "earlier\n")
    result = _next(layout)
    assert result.guidance_file is None
    assert _packet(layout).read_text(encoding="utf-8") == "earlier\n"


def test_a_failed_removal_is_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _layout(tmp_path)
    _item(layout)

    def boom(target: Path) -> bool:
        raise OSError("busy")

    monkeypatch.setattr(work, "remove_guidance", boom)
    result = _next(layout)
    assert result.guidance_file is None
    assert result.guidance.warnings[-1] == f"stale guidance file not removed: {_packet(layout)}: busy"


# -- the hosted judge ------------------------------------------------------------


def _judge_on(layout) -> None:
    workflow = layout.root / "workflow.yaml"
    text = workflow.read_text(encoding="utf-8").replace(
        "guidance: {enabled: true}", "guidance: {enabled: true, judge: true}"
    )
    workflow.write_text(text, encoding="utf-8", newline="\n")


def _scored(calls: list[tuple[str, float]]):
    def sender(body, api_key, timeout):
        calls.append((api_key, timeout))
        return {"answers": {key: {"type": "noul", "noul": 0.9} for key in body["questions"]}}

    return sender


def test_the_judge_reads_the_key_from_the_environment_run_next_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _world(tmp_path)
    _judge_on(layout)
    calls: list[tuple[str, float]] = []
    monkeypatch.setattr("gw_pipeline.guidance.judge.post", _scored(calls))
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "from-os-environ")  # never read: only the passed mapping is
    request = GuidanceRequest("auto")
    result = work.run_next(layout, ITEM, dry_run=False, guidance=request, environ={"AI_GATEWAY_API_KEY": "passed"})
    assert [key for key, _ in calls] == ["passed"]
    assert result.guidance.judged is True and _ids(result) == ["C1", "C2"]
    assert {entry.score for entry in result.guidance.entries} == {0.9}


def test_the_judge_with_no_environment_is_skipped_with_the_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = _world(tmp_path)
    _judge_on(layout)
    calls: list[tuple[str, float]] = []
    monkeypatch.setattr("gw_pipeline.guidance.judge.post", _scored(calls))
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "from-os-environ")
    result = _next(layout)
    assert calls == []
    assert result.guidance.judged is False and _ids(result) == ["C1"]
    assert assembly.JUDGE_SKIPPED_WARNING in result.guidance.warnings


def test_the_judge_setting_off_never_calls_the_judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = _world(tmp_path)
    calls: list[tuple[str, float]] = []
    monkeypatch.setattr("gw_pipeline.guidance.judge.post", _scored(calls))
    result = work.run_next(
        layout, ITEM, dry_run=False, guidance=GuidanceRequest("auto"), environ={"AI_GATEWAY_API_KEY": "k"}
    )
    assert calls == [] and result.guidance.judged is False
