"""The hosted judge: Jev scores every guidance candidate at plan and execute.

Opt-in (`workflow.guidance.judge`). Request building, splitting, response
parsing and admission are pure; `judge` runs them against a **sender**, a
callable that posts one JSON body with a timeout and returns the decoded
answer or raises `SendError` (D-001). The default sender, `post`, is stdlib
`urllib`, looked up at call time so a test can replace it. Nothing here reads
the environment: the caller hands over the API key (D-002).

**The prompt is frozen with the floor** (D-003). `RULE`, `DOING` and
`QUESTION` are copied verbatim from the hosted-judge prototype, and 0.65 was
measured with exactly that wording against `JUDGE_MODEL`. Changing any of
them, or the model, means re-running the relevance-set measurement with the
frozen scripts before trusting `JUDGE_FLOOR`, and bumping
`record.GUIDANCE_SELECTOR_VERSION` so judged records made the old way are
recomputed (D-012).

One deadline (`JUDGE_TIMEOUT`) covers the whole judge. Candidates are split
into requests of about `JUDGE_CHUNK_TOKENS` estimated tokens, sent in
parallel; a timeout, a connection error, a 429 or a 5xx is retried once with
whatever time is left (D-005). The result is all or nothing: one request that
still fails fails the judge (D-004).
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "DOING",
    "JUDGE_CAP",
    "JUDGE_CHUNK_TOKENS",
    "JUDGE_FLOOR",
    "JUDGE_MODEL",
    "JUDGE_TIMEOUT",
    "JUDGE_URL",
    "KEY_VARIABLE",
    "QUESTION",
    "RULE",
    "Answer",
    "Clock",
    "JudgeOutcome",
    "SendError",
    "Sender",
    "admit",
    "build_request",
    "entry_text",
    "judge",
    "parse_response",
    "post",
    "split",
]

#: The pinned judge. Bumping it bumps `record.GUIDANCE_SELECTOR_VERSION` (D-012).
JUDGE_MODEL: Final = "typesafe-ai/jev-1.14.0"
JUDGE_URL: Final = "https://ai-gateway.vercel.sh/typesafe/v1/systemone"
#: The only environment variable guidance reads, from the mapping its caller passes.
KEY_VARIABLE: Final = "AI_GATEWAY_API_KEY"
#: A candidate scoring at least this is admitted.
JUDGE_FLOOR: Final = 0.65
#: At most this many judged entries are admitted.
JUDGE_CAP: Final = 8
#: Seconds for the whole judge, parallel requests and the retry included.
JUDGE_TIMEOUT: Final = 5.0
#: Estimated tokens per request: the rule and stage query once, each entry at characters / 3.5 + 40.
JUDGE_CHUNK_TOKENS: Final = 24000
_CHARS_PER_TOKEN: Final = 3.5
_QUESTION_OVERHEAD: Final = 40

# Frozen with the floor (D-003): verbatim from the prototype's judge.py.
RULE: Final = (
    "Guidance is a short list of claims and decisions from a project wiki that is pushed to a coding agent "
    "before it works on an item. An entry HELPS only if it would change or confirm a choice this item has to "
    "make: a constraint the change must respect, a decision that settles a question it faces, a pitfall it "
    "has to avoid, or a non-obvious fact about the code it changes. House rules count when the kind of change "
    "triggers them, even if the topic differs. An entry does NOT help if it only shares the package, area or "
    "topic, is generic advice, or concerns a neighbouring part of the system. Most entries do not help, and "
    "for some items none do."
)
DOING: Final[Mapping[str, str]] = {
    "plan": "breaking the design into tasks and choosing files",
    "execute": "writing the code",
}
QUESTION: Final = "Does this wiki entry help with the work item? Entry: {entry}"

_RETRYABLE_STATUS: Final = frozenset((429,))


class SendError(Exception):
    """One request that did not produce an answer: a short *reason* and whether it may be retried."""

    def __init__(self, reason: str, *, retryable: bool) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


#: Posts one JSON body with a bearer key and a timeout in seconds; returns the decoded answer or raises `SendError`.
Sender = Callable[[Mapping[str, object], str, float], object]
#: Monotonic seconds.
Clock = Callable[[], float]


def post(body: Mapping[str, object], api_key: str, timeout: float) -> object:
    """The default sender: one `urllib` POST to `JUDGE_URL`."""
    request = urllib.request.Request(
        JUDGE_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        retryable = exc.code in _RETRYABLE_STATUS or exc.code >= 500
        raise SendError(f"http {exc.code}", retryable=retryable) from exc
    except TimeoutError as exc:
        raise SendError("timeout", retryable=True) from exc
    except urllib.error.URLError as exc:
        timed_out = isinstance(exc.reason, TimeoutError | socket.timeout)
        raise SendError("timeout" if timed_out else "connection error", retryable=True) from exc
    except OSError as exc:
        raise SendError("connection error", retryable=True) from exc
    try:
        return json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SendError("bad response", retryable=False) from exc


def entry_text(title: str, claim: str) -> str:
    """One candidate as the judge sees it: `(<page title>) <claim text>`."""
    return f"({title}) {claim}"


def build_request(stage: str, query: str, entries: Sequence[tuple[int, str]]) -> dict[str, object]:
    """The body for one request: the frozen rule, the stage, the stage query and one `noul` question per entry."""
    return {
        "model": JUDGE_MODEL,
        "state": {"rule": RULE, "stage": f"{stage}: {DOING[stage]}", "work_item": query},
        "questions": {
            str(index): {"type": "noul", "instructions": QUESTION.format(entry=text)} for index, text in entries
        },
        "providerOptions": {"gateway": {"zeroDataRetention": True}},
    }


def split(
    query: str, entries: Sequence[tuple[int, str]], *, chunk: int = JUDGE_CHUNK_TOKENS
) -> list[list[tuple[int, str]]]:
    """*entries* in order, cut into requests of at most *chunk* estimated tokens each.

    The rule and the stage query count once per request; each entry counts its
    characters / 3.5 plus 40. A request always holds at least one entry.
    """
    base = len(RULE + query) / _CHARS_PER_TOKEN
    parts: list[list[tuple[int, str]]] = [[]]
    used = 0.0
    for entry in entries:
        cost = len(entry[1]) / _CHARS_PER_TOKEN + _QUESTION_OVERHEAD
        if parts[-1] and base + used + cost > chunk:
            parts.append([])
            used = 0.0
        parts[-1].append(entry)
        used += cost
    return [part for part in parts if part]


@dataclass(frozen=True, slots=True)
class Answer:
    """One request's answer: the score per asked index, then input tokens and cost."""

    scores: dict[int, float]
    input_tokens: int
    cost: float


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def parse_response(raw: object, indices: Sequence[int]) -> Answer:
    """The score for each of *indices*, then input tokens and cost.

    Raises `SendError("bad response")`, not retryable, for an answer that is
    not an object, lacks any asked question's score, or has a score outside 0
    to 1. Usage and cost are bookkeeping: missing or odd values count as zero.
    """
    bad = SendError("bad response", retryable=False)
    if not isinstance(raw, Mapping):
        raise bad
    answers = raw.get("answers")
    if not isinstance(answers, Mapping):
        raise bad
    scores: dict[int, float] = {}
    for index in indices:
        answer = answers.get(str(index))
        score = _number(answer.get("noul")) if isinstance(answer, Mapping) else None
        if score is None or not 0.0 <= score <= 1.0:
            raise bad
        scores[index] = score
    usage = raw.get("usage")
    tokens = usage.get("input_tokens") if isinstance(usage, Mapping) else None
    input_tokens = tokens if isinstance(tokens, int) and not isinstance(tokens, bool) else 0
    metadata = raw.get("provider_metadata")
    gateway = metadata.get("gateway") if isinstance(metadata, Mapping) else None
    cost = gateway.get("cost") if isinstance(gateway, Mapping) else None
    try:
        spent = float(cost) if isinstance(cost, str | int | float) and not isinstance(cost, bool) else 0.0
    except ValueError:
        spent = 0.0
    return Answer(scores, input_tokens, spent)


def admit(scores: Mapping[int, float]) -> list[int]:
    """The admitted indices: score at least `JUDGE_FLOOR`, highest first, ties by index (offline rank).

    At most `JUDGE_CAP`.
    """
    passing = [index for index, score in scores.items() if score >= JUDGE_FLOOR]
    return sorted(passing, key=lambda index: (-scores[index], index))[:JUDGE_CAP]


@dataclass(frozen=True, slots=True)
class JudgeOutcome:
    """One judge attempt. `scores` maps a candidate's index to its score, and is `None` unless judged."""

    status: Literal["judged", "failed", "skipped"]
    scores: dict[int, float] | None
    reason: str | None  # the failure's short reason, or "no key" when skipped
    wall_ms: float
    retries: int
    input_tokens: int
    cost: float
    model: str = JUDGE_MODEL

    @property
    def outcome(self) -> str:
        """`judged`, `failed: <reason>` or `skipped: no key`, as the log writes it (D-010)."""
        return self.status if self.reason is None else f"{self.status}: {self.reason}"


@dataclass(slots=True)
class _Part:
    answer: Answer | None = None
    error: SendError | None = None
    retries: int = 0


def _ask(
    part: Sequence[tuple[int, str]],
    stage: str,
    query: str,
    api_key: str,
    sender: Sender,
    clock: Clock,
    deadline: float,
) -> _Part:
    """One request with its one retry, inside the shared *deadline*."""
    body = build_request(stage, query, part)
    indices = [index for index, _ in part]
    result = _Part()
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            result.error = result.error or SendError("timeout", retryable=True)
            return result
        try:
            answer = parse_response(sender(body, api_key, remaining), indices)
        except SendError as exc:
            if not exc.retryable or result.retries >= 1:
                result.error = exc
                return result
            result.error = exc
            result.retries += 1
            continue
        result.answer, result.error = answer, None
        return result


def _settled(future: Future[_Part], done: set[Future[_Part]]) -> _Part:
    """A finished request's result; a timeout for one still running, an error for one that raised."""
    if future not in done:
        return _Part(error=SendError("timeout", retryable=True))
    if future.exception() is not None:
        return _Part(error=SendError("error", retryable=False))
    return future.result()


def judge(
    stage: str,
    query: str,
    texts: Sequence[str],
    *,
    api_key: str | None,
    sender: Sender | None = None,
    clock: Clock | None = None,
    timeout: float = JUDGE_TIMEOUT,
) -> JudgeOutcome:
    """Score every one of *texts* (already in `entry_text` form) for *stage* and *query*.

    No key means no call: a `skipped` outcome. Any request that still fails
    after its retry makes the whole outcome `failed`, with the first failing
    request's reason. Never raises for a network or answer problem.
    """
    clock = clock if clock is not None else time.monotonic
    start = clock()
    if not api_key:
        return JudgeOutcome("skipped", None, "no key", 0.0, 0, 0, 0.0)
    send = sender if sender is not None else post
    deadline = start + timeout
    parts = split(query, list(enumerate(texts)))
    pool = ThreadPoolExecutor(max_workers=max(1, len(parts)))
    try:
        futures = [pool.submit(_ask, part, stage, query, api_key, send, clock, deadline) for part in parts]
        done, _ = wait(futures, timeout=max(0.0, deadline - clock()))
        results = [_settled(future, done) for future in futures]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    wall_ms = round((clock() - start) * 1000, 1)
    retries = sum(result.retries for result in results)
    tokens = sum(result.answer.input_tokens for result in results if result.answer is not None)
    cost = sum(result.answer.cost for result in results if result.answer is not None)
    failure = next((result.error for result in results if result.answer is None), None)
    if failure is not None:
        return JudgeOutcome("failed", None, failure.reason, wall_ms, retries, tokens, cost)
    scores: dict[int, float] = {}
    for result in results:
        assert result.answer is not None
        scores.update(result.answer.scores)
    return JudgeOutcome("judged", scores, None, wall_ms, retries, tokens, cost)
