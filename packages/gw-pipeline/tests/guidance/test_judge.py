"""The hosted judge: request, split, parse, admission, retries and the shared deadline."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
from collections.abc import Mapping
from typing import Any

import pytest
from gw_pipeline.guidance import judge as gj
from gw_pipeline.guidance import record as gr

# -- frozen with the floor (D-003) ---------------------------------------------


def test_the_prompt_and_pin_are_frozen() -> None:
    """A wording, model or number change must fail here: re-measure before trusting 0.65 (D-003, D-012)."""
    assert gj.RULE == (
        "Guidance is a short list of claims and decisions from a project wiki that is pushed to a coding agent "
        "before it works on an item. An entry HELPS only if it would change or confirm a choice this item has to "
        "make: a constraint the change must respect, a decision that settles a question it faces, a pitfall it "
        "has to avoid, or a non-obvious fact about the code it changes. House rules count when the kind of "
        "change triggers them, even if the topic differs. An entry does NOT help if it only shares the package, "
        "area or topic, is generic advice, or concerns a neighbouring part of the system. Most entries do not "
        "help, and for some items none do."
    )
    assert dict(gj.DOING) == {
        "plan": "breaking the design into tasks and choosing files",
        "execute": "writing the code",
    }
    assert gj.QUESTION == "Does this wiki entry help with the work item? Entry: {entry}"
    assert (gj.JUDGE_FLOOR, gj.JUDGE_CAP, gj.JUDGE_TIMEOUT, gj.JUDGE_CHUNK_TOKENS) == (0.65, 8, 5.0, 24000)
    assert gj.JUDGE_URL == "https://ai-gateway.vercel.sh/typesafe/v1/systemone"


def test_a_model_bump_bumps_the_selector_version() -> None:
    """Change both together (D-012): judged records from the old model must be recomputed."""
    assert (gj.JUDGE_MODEL, gr.GUIDANCE_SELECTOR_VERSION) == ("typesafe-ai/jev-1.14.0", 1)


# -- the request ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("stage", "doing"),
    [("plan", "breaking the design into tasks and choosing files"), ("execute", "writing the code")],
)
def test_the_request_body(stage: str, doing: str) -> None:
    body = gj.build_request(stage, "the query", [(0, gj.entry_text("Page", "A claim.")), (3, "(P) b")])
    assert body == {
        "model": "typesafe-ai/jev-1.14.0",
        "state": {"rule": gj.RULE, "stage": f"{stage}: {doing}", "work_item": "the query"},
        "questions": {
            "0": {
                "type": "noul",
                "instructions": "Does this wiki entry help with the work item? Entry: (Page) A claim.",
            },
            "3": {"type": "noul", "instructions": "Does this wiki entry help with the work item? Entry: (P) b"},
        },
        "providerOptions": {"gateway": {"zeroDataRetention": True}},
    }


# -- splitting (D-004) -----------------------------------------------------------


def _entries(count: int, chars: int) -> list[tuple[int, str]]:
    return [(index, "x" * chars) for index in range(count)]


def test_a_list_that_fits_is_one_request() -> None:
    assert len(gj.split("q", _entries(10, 100))) == 1


def test_a_list_needing_three_is_three_requests_in_order() -> None:
    entries = _entries(30, 7000)  # 2,040 estimated tokens each; eleven per 24,000 after the rule
    parts = gj.split("q", entries)
    assert len(parts) == 3
    assert [entry for part in parts for entry in part] == entries


def test_the_estimate_boundary() -> None:
    base = len(gj.RULE + "q") / 3.5
    per = 350 / 3.5 + 40  # 140
    fits = int((1000 - base) // per)
    assert len(gj.split("q", _entries(fits, 350), chunk=1000)) == 1
    assert len(gj.split("q", _entries(fits + 1, 350), chunk=1000)) == 2


def test_an_entry_larger_than_a_request_still_goes_alone() -> None:
    assert gj.split("q", [(0, "x" * 200000), (1, "y")], chunk=1000) == [[(0, "x" * 200000)], [(1, "y")]]


# -- parsing ---------------------------------------------------------------------


def _answer(scores: Mapping[int, object], *, tokens: object = 360, cost: object = "0.00001512") -> dict[str, Any]:
    return {
        "model": gj.JUDGE_MODEL,
        "answers": {str(index): {"type": "noul", "noul": score} for index, score in scores.items()},
        "usage": {"input_tokens": tokens, "output_tokens": 36},
        "provider_metadata": {"gateway": {"cost": cost}},
    }


def test_parse_reads_scores_tokens_and_cost() -> None:
    assert gj.parse_response(_answer({0: 0.81, 1: 0}), [0, 1]) == gj.Answer({0: 0.81, 1: 0.0}, 360, 0.00001512)


@pytest.mark.parametrize(
    "raw",
    [
        "not an object",
        {"answers": "nope"},
        _answer({0: 0.5}),  # missing question 1
        _answer({0: 0.5, 1: 1.2}),
        _answer({0: 0.5, 1: -0.1}),
        _answer({0: 0.5, 1: "0.4"}),
        _answer({0: 0.5, 1: True}),
        {"answers": {"0": 0.5, "1": 0.5}},
    ],
)
def test_a_malformed_answer_is_a_bad_response_not_retried(raw: object) -> None:
    with pytest.raises(gj.SendError) as caught:
        gj.parse_response(raw, [0, 1])
    assert (caught.value.reason, caught.value.retryable) == ("bad response", False)


@pytest.mark.parametrize(("tokens", "cost"), [(None, None), (True, "nan-ish"), ("12", [1])])
def test_odd_usage_and_cost_count_as_zero(tokens: object, cost: object) -> None:
    assert gj.parse_response(_answer({0: 0.7}, tokens=tokens, cost=cost), [0]) == gj.Answer({0: 0.7}, 0, 0.0)


def test_missing_usage_and_metadata_count_as_zero() -> None:
    assert gj.parse_response({"answers": {"0": {"noul": 1}}}, [0]) == gj.Answer({0: 1.0}, 0, 0.0)


# -- admission (D-006) -----------------------------------------------------------


def test_the_floor_is_inclusive() -> None:
    assert gj.admit({0: 0.65, 1: 0.6499}) == [0]


def test_ten_above_the_floor_admit_eight() -> None:
    assert len(gj.admit({index: 0.9 for index in range(10)})) == 8


def test_order_is_by_score_then_offline_rank() -> None:
    assert gj.admit({0: 0.7, 1: 0.9, 2: 0.7, 3: 0.95, 4: 0.1}) == [3, 1, 0, 2]


def test_nothing_above_the_floor_admits_nothing() -> None:
    assert gj.admit({0: 0.3, 1: 0.64}) == []


# -- judge: the sender, retries and the deadline (D-005) -------------------------


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class FakeSender:
    """Replies from a script, one step per call; a step is an answer, a `SendError`, or a callable."""

    def __init__(self, *steps: object, clock: FakeClock | None = None, advance: float = 0.0) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[Mapping[str, object], str, float]] = []
        self.clock = clock
        self.advance = advance
        self.lock = threading.Lock()

    def __call__(self, body: Mapping[str, object], api_key: str, timeout: float) -> object:
        with self.lock:
            self.calls.append((body, api_key, timeout))
            step = self.steps.pop(0)
            if self.clock is not None:
                self.clock.now += self.advance
        if callable(step):
            step = step(body)
        if isinstance(step, Exception):
            raise step
        return step


def _all(body: Mapping[str, object], score: float = 0.8) -> dict[str, Any]:
    questions = body["questions"]
    assert isinstance(questions, Mapping)
    return _answer({int(key): score for key in questions})


TIMEOUT = gj.SendError("timeout", retryable=True)


def _run(sender: FakeSender, texts: list[str] | None = None, clock: FakeClock | None = None) -> gj.JudgeOutcome:
    return gj.judge(
        "plan", "the query", texts or ["(A) a", "(B) b"], api_key="k", sender=sender, clock=clock or FakeClock()
    )


def test_no_key_makes_no_call() -> None:
    sender = FakeSender()
    outcome = gj.judge("plan", "q", ["(A) a"], api_key=None, sender=sender)
    assert (outcome.status, outcome.scores, outcome.outcome) == ("skipped", None, "skipped: no key")
    assert gj.judge("plan", "q", ["(A) a"], api_key="", sender=sender).status == "skipped"
    assert sender.calls == []


def test_a_judged_outcome_carries_scores_and_bookkeeping() -> None:
    sender = FakeSender(_all)
    outcome = _run(sender)
    assert outcome.status == "judged" and outcome.outcome == "judged"
    assert outcome.scores == {0: 0.8, 1: 0.8}
    assert (outcome.retries, outcome.input_tokens, outcome.cost, outcome.model) == (0, 360, 0.00001512, gj.JUDGE_MODEL)
    assert sender.calls[0][1] == "k"
    assert sender.calls[0][2] == pytest.approx(5.0)


def test_timeout_then_success_is_judged() -> None:
    outcome = _run(FakeSender(TIMEOUT, _all))
    assert (outcome.status, outcome.retries) == ("judged", 1)


def test_timeout_twice_fails() -> None:
    outcome = _run(FakeSender(TIMEOUT, TIMEOUT))
    assert (outcome.status, outcome.reason, outcome.retries, outcome.scores) == ("failed", "timeout", 1, None)
    assert outcome.outcome == "failed: timeout"


def test_503_then_success_is_judged() -> None:
    assert _run(FakeSender(gj.SendError("http 503", retryable=True), _all)).status == "judged"


@pytest.mark.parametrize("code", ["http 400", "http 401", "http 403"])
def test_client_errors_fail_at_once(code: str) -> None:
    sender = FakeSender(gj.SendError(code, retryable=False), _all)
    outcome = _run(sender)
    assert (outcome.status, outcome.reason, len(sender.calls)) == ("failed", code, 1)


@pytest.mark.parametrize(
    "reply",
    [
        lambda body: _answer({0: 0.9}),  # a missing score
        lambda body: _all(body, 1.2),
        gj.SendError("bad response", retryable=False),  # what `post` raises for a non-JSON body
    ],
)
def test_bad_responses_fail_at_once(reply: object) -> None:
    sender = FakeSender(reply, _all)
    outcome = _run(sender)
    assert (outcome.status, outcome.reason, len(sender.calls)) == ("failed", "bad response", 1)


def test_the_retry_gets_only_what_is_left_of_the_deadline() -> None:
    clock = FakeClock()
    sender = FakeSender(TIMEOUT, _all, clock=clock, advance=4.0)
    outcome = _run(sender, clock=clock)
    assert outcome.status == "judged"
    assert [call[2] for call in sender.calls] == [pytest.approx(5.0), pytest.approx(1.0)]


def test_no_retry_once_the_deadline_has_passed() -> None:
    clock = FakeClock()
    sender = FakeSender(TIMEOUT, _all, clock=clock, advance=5.5)
    outcome = _run(sender, clock=clock)
    assert (outcome.status, outcome.reason, len(sender.calls)) == ("failed", "timeout", 1)


def test_a_sender_that_raises_something_else_fails_the_judge() -> None:
    outcome = _run(FakeSender(RuntimeError("boom")))
    assert (outcome.status, outcome.reason) == ("failed", "error")


def test_a_request_still_running_past_the_deadline_is_a_timeout() -> None:
    release = threading.Event()

    def hang(body: Mapping[str, object]) -> object:
        release.wait(5)
        return _all(body)

    try:
        outcome = gj.judge("plan", "q", ["(A) a"], api_key="k", sender=FakeSender(hang), timeout=0.01)
    finally:
        release.set()
    assert (outcome.status, outcome.reason) == ("failed", "timeout")


# -- split requests (D-004) -------------------------------------------------------

BIG = ["(P) " + "x" * 50000 for _ in range(3)]  # one request each


def test_requests_run_in_parallel_and_one_floor_covers_them() -> None:
    barrier = threading.Barrier(3, timeout=2)

    def together(body: Mapping[str, object]) -> object:
        barrier.wait()  # only returns when all three requests are in flight at once
        questions = body["questions"]
        assert isinstance(questions, Mapping)
        index = int(next(iter(questions)))
        return _answer({index: [0.9, 0.5, 0.7][index]})

    sender = FakeSender(together, together, together)
    outcome = _run(sender, BIG)
    assert outcome.status == "judged" and len(sender.calls) == 3
    assert outcome.scores is not None and gj.admit(outcome.scores) == [0, 2]
    assert (outcome.input_tokens, outcome.cost) == (1080, pytest.approx(3 * 0.00001512))


def test_requests_share_the_deadline() -> None:
    sender = FakeSender(_all, _all, _all)
    _run(sender, BIG)
    assert {round(call[2], 6) for call in sender.calls} == {5.0}


def test_one_request_failing_after_its_retry_fails_the_whole_judge() -> None:
    def by_part(body: Mapping[str, object]) -> object:
        questions = body["questions"]
        assert isinstance(questions, Mapping)
        return TIMEOUT if "1" in questions else _all(body)

    sender = FakeSender(*[by_part] * 4)
    outcome = _run(sender, BIG[:2])
    assert (outcome.status, outcome.reason, outcome.scores, outcome.retries) == ("failed", "timeout", None, 1)
    assert outcome.input_tokens == 360  # the request that answered still counts


# -- the default sender ------------------------------------------------------------


class _Response(io.BytesIO):
    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _urlopen(result: object) -> Any:
    seen: dict[str, object] = {}

    def fake(request: Any, timeout: float) -> object:
        seen.update(url=request.full_url, data=request.data, headers=dict(request.header_items()), timeout=timeout)
        if isinstance(result, BaseException):
            raise result
        return result

    fake.seen = seen  # type: ignore[attr-defined]
    return fake


def test_post_sends_the_body_with_the_bearer_key(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _urlopen(_Response(json.dumps({"ok": 1}).encode()))
    monkeypatch.setattr(gj.urllib.request, "urlopen", fake)
    assert gj.post({"a": 1}, "secret", 4.5) == {"ok": 1}
    seen = fake.seen
    assert seen["url"] == gj.JUDGE_URL and seen["timeout"] == 4.5
    assert json.loads(seen["data"]) == {"a": 1}
    assert seen["headers"]["Authorization"] == "Bearer secret"


def _http(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(gj.JUDGE_URL, code, "x", {}, io.BytesIO(b""))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("error", "reason", "retryable"),
    [
        (_http(429), "http 429", True),
        (_http(503), "http 503", True),
        (_http(500), "http 500", True),
        (_http(400), "http 400", False),
        (_http(401), "http 401", False),
        (_http(403), "http 403", False),
        (TimeoutError("t"), "timeout", True),
        (TimeoutError("t"), "timeout", True),
        (urllib.error.URLError(TimeoutError("t")), "timeout", True),
        (urllib.error.URLError("refused"), "connection error", True),
        (ConnectionResetError("reset"), "connection error", True),
    ],
)
def test_post_maps_failures(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, reason: str, retryable: bool
) -> None:
    monkeypatch.setattr(gj.urllib.request, "urlopen", _urlopen(error))
    with pytest.raises(gj.SendError) as caught:
        gj.post({}, "k", 1.0)
    assert (caught.value.reason, caught.value.retryable) == (reason, retryable)


def test_post_maps_a_non_json_body_to_bad_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gj.urllib.request, "urlopen", _urlopen(_Response(b"<html>")))
    with pytest.raises(gj.SendError) as caught:
        gj.post({}, "k", 1.0)
    assert (caught.value.reason, caught.value.retryable) == ("bad response", False)


def test_judge_defaults_to_post(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gj, "post", FakeSender(_all))
    assert gj.judge("execute", "q", ["(A) a"], api_key="k").status == "judged"
