"""The guidance record and log: JSON form, the reuse key, atomic writes, malformed records."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from gw_pipeline.guidance import record as gr


def _record(**changes: object) -> gr.GuidanceRecord:
    fields: dict[str, object] = {
        "selector_version": gr.GUIDANCE_SELECTOR_VERSION,
        "query_hash": gr.query_hash("walk the graph"),
        "mode": gr.OFFLINE,
        "judged": False,
        "computed_at": "2026-12-13T00:00:00.000000Z",
        "admitted": (gr.RecordedEntry("claim", "C1", "explanations/a", "A", "Walk it.", ("a.py",)),),
        "candidates": (
            gr.RecordedCandidate("C1", "explanations/a", 2.5, None, True),
            gr.RecordedCandidate("C2", "explanations/a", 0.0, None, False),
        ),
    }
    fields.update(changes)
    return gr.GuidanceRecord(**fields)  # type: ignore[arg-type]


def test_query_hash_is_sha256_hex() -> None:
    digest = gr.query_hash("q")
    assert len(digest) == 64 and digest == gr.query_hash("q") != gr.query_hash("r")


def test_record_path_mirrors_the_item_path() -> None:
    got = gr.record_path(Path("/c/records"), "work/epic-a/children/feature-b", "plan")
    assert got == Path("/c/records/work/epic-a/children/feature-b/plan.json")


def test_record_round_trips_through_its_file(tmp_path: Path) -> None:
    path = tmp_path / "r" / "plan.json"
    record = _record()
    gr.write_record(path, record)
    assert gr.read_record(path) == record
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["record_schema_version"] == gr.RECORD_SCHEMA_VERSION
    assert raw["candidates"][1] == {
        "id": "C2",
        "page": "explanations/a",
        "text_score": 0.0,
        "jev_score": None,
        "admitted": False,
    }
    assert raw["admitted"][0]["constrains"] == ["a.py"]


def test_a_missing_record_reads_as_none(tmp_path: Path) -> None:
    assert gr.read_record(tmp_path / "none.json") is None


def test_matches_needs_hash_mode_and_selector_version() -> None:
    record = _record()
    digest = record.query_hash
    assert record.matches(query_hash=digest, mode="offline")
    assert not record.matches(query_hash=gr.query_hash("other"), mode="offline")
    assert not record.matches(query_hash=digest, mode="judged")
    assert not _record(selector_version=gr.GUIDANCE_SELECTOR_VERSION + 1).matches(query_hash=digest, mode="offline")


def _broken(record: dict[str, object], key: str, value: object) -> dict[str, object]:
    copy = json.loads(json.dumps(record))
    if value is _DELETE:
        del copy[key]
    else:
        copy[key] = value
    return copy


_DELETE = object()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("record_schema_version", gr.RECORD_SCHEMA_VERSION + 1),
        ("record_schema_version", True),
        ("query_hash", _DELETE),
        ("query_hash", 3),
        ("selector_version", "1"),
        ("selector_version", False),
        ("judged", "no"),
        ("mode", "magic"),
        ("admitted", {}),
        ("admitted", [[]]),
        ("admitted", [{"kind": "rule", "id": "x", "page": "p", "title": "t", "claim": "c", "constrains": []}]),
        ("admitted", [{"kind": "claim", "id": "x", "page": "p", "title": "t", "claim": "c", "constrains": [1]}]),
        ("candidates", [{"id": "x", "page": "p", "text_score": "high", "jev_score": None, "admitted": True}]),
        ("candidates", [{"id": "x", "page": "p", "text_score": True, "jev_score": None, "admitted": True}]),
        ("candidates", [{"id": "x", "page": "p", "text_score": 1, "jev_score": "z", "admitted": True}]),
    ],
)
def test_a_malformed_record_raises_record_error(tmp_path: Path, key: str, value: object) -> None:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(_broken(_record().to_json(), key, value)), encoding="utf-8")
    with pytest.raises(gr.RecordError):
        gr.read_record(path)


def test_judged_mode_and_integer_scores_read_back(tmp_path: Path) -> None:
    raw = _record(mode="judged").to_json()
    raw["candidates"][0]["text_score"] = 2
    raw["candidates"][0]["jev_score"] = 1
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    got = gr.read_record(path)
    assert got is not None and got.mode == "judged"
    assert got.candidates[0].text_score == 2.0 and got.candidates[0].jev_score == 1.0


@pytest.mark.parametrize("text", ["{not json", "[]", "\xff"])
def test_bad_json_or_a_non_object_raises_record_error(tmp_path: Path, text: str) -> None:
    path = tmp_path / "plan.json"
    if text == "\xff":
        path.write_bytes(b"\xff\xfe")
    else:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(gr.RecordError):
        gr.read_record(path)


def test_an_unreadable_record_raises_record_error(tmp_path: Path) -> None:
    (tmp_path / "plan.json").mkdir()  # a directory where the file should be
    with pytest.raises(gr.RecordError):
        gr.read_record(tmp_path / "plan.json")


def test_a_failed_write_leaves_the_old_record_and_no_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "plan.json"
    old = _record()
    gr.write_record(path, old)

    def boom(self: Path, target: Path) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        gr.write_record(path, _record(query_hash="new"))
    monkeypatch.undo()
    assert gr.read_record(path) == old
    assert [p.name for p in tmp_path.iterdir()] == ["plan.json"]


def test_append_log_writes_one_json_line_per_call(tmp_path: Path) -> None:
    path = tmp_path / "g" / "log.jsonl"
    line = gr.LogLine(
        at="2026-12-13T00:00:00.000000Z",
        item_path="work/a",
        phase="plan",
        query_hash="h",
        mode="offline",
        judged=False,
        judge_latency_ms=None,
        judge_failure=False,
        admitted=(gr.RecordedCandidate("C1", "explanations/a", 2.5, None, True),),
    )
    gr.append_log(path, line)
    gr.append_log(path, line)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0]) == {
        "at": "2026-12-13T00:00:00.000000Z",
        "item_path": "work/a",
        "phase": "plan",
        "query_hash": "h",
        "mode": "offline",
        "judged": False,
        "judge_latency_ms": None,
        "judge_failure": False,
        "judge_model": None,
        "judge_outcome": None,
        "judge_retries": None,
        "judge_input_tokens": None,
        "judge_cost": None,
        "admitted": [{"id": "C1", "page": "explanations/a", "text_score": 2.5, "jev_score": None}],
    }


def test_a_judge_attempt_logs_model_outcome_time_retries_tokens_and_cost(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    line = gr.LogLine(
        at="2026-12-13T00:00:00.000000Z",
        item_path="work/a",
        phase="execute",
        query_hash="h",
        mode=gr.JUDGED,
        judged=False,
        judge_latency_ms=5012.0,
        judge_failure=True,
        admitted=(),
        judge_model="typesafe-ai/jev-1.14.0",
        judge_outcome="failed: timeout",
        judge_retries=1,
        judge_input_tokens=0,
        judge_cost=0.0,
    )
    gr.append_log(path, line)
    logged = json.loads(path.read_text(encoding="utf-8"))
    assert {key: logged[key] for key in logged if key.startswith("judge_")} == {
        "judge_latency_ms": 5012.0,
        "judge_failure": True,
        "judge_model": "typesafe-ai/jev-1.14.0",
        "judge_outcome": "failed: timeout",
        "judge_retries": 1,
        "judge_input_tokens": 0,
        "judge_cost": 0.0,
    }


def test_an_admitted_entry_keeps_its_judge_score(tmp_path: Path) -> None:
    entry = gr.RecordedEntry("claim", "C1", "explanations/a", "A", "Walk it.", (), score=0.81)
    record = _record(mode=gr.JUDGED, judged=True, admitted=(entry,))
    path = tmp_path / "r.json"
    gr.write_record(path, record)
    assert gr.read_record(path) == record


def test_a_record_written_before_the_judge_reads_with_no_score(tmp_path: Path) -> None:
    raw = _record().to_json()
    for entry in raw["admitted"]:
        del entry["score"]
    path = tmp_path / "r.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    record = gr.read_record(path)
    assert record is not None and record.admitted[0].score is None


def test_guidance_paths_sit_under_the_cache_guidance_directory() -> None:
    assert gr.guidance_paths(Path("/c")) == (Path("/c/guidance/records"), Path("/c/guidance/log.jsonl"))
