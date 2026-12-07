"""The bounded lost-race retry policy."""

import time

import pytest
from work_tracker_okf.retry import LOST_RACE, LostRacePolicy, bounded_retry


def test_returns_first_non_retryable_without_sleeping() -> None:
    sleeps: list[float] = []
    calls: list[int] = []

    def attempt(n: int) -> str:
        calls.append(n)
        return "ok"

    result = bounded_retry(attempt, lambda _: False, LostRacePolicy(sleep=sleeps.append))

    assert result == "ok"
    assert calls == [0]
    assert sleeps == []


def test_retries_with_exponential_backoff_until_success() -> None:
    sleeps: list[float] = []
    calls: list[int] = []

    def attempt(n: int) -> int:
        calls.append(n)
        return n

    result = bounded_retry(attempt, lambda n: n < 2, LostRacePolicy(sleep=sleeps.append))

    assert result == 2
    assert calls == [0, 1, 2]
    assert sleeps == [0.05, 0.1]


def test_cap_returns_last_result_unchanged() -> None:
    sleeps: list[float] = []

    result = bounded_retry(lambda n: ("r", n), lambda _: True, LostRacePolicy(sleep=sleeps.append))

    assert result == ("r", 2)
    assert sleeps == [0.05, 0.1]


def test_attempts_of_one_never_sleeps() -> None:
    sleeps: list[float] = []
    calls: list[int] = []

    def attempt(n: int) -> int:
        calls.append(n)
        return n

    result = bounded_retry(attempt, lambda _: True, LostRacePolicy(attempts=1, sleep=sleeps.append))

    assert result == 0
    assert calls == [0]
    assert sleeps == []


def test_default_policy_values() -> None:
    assert LOST_RACE.attempts == 3
    assert LOST_RACE.base_delay == 0.05
    assert LOST_RACE.sleep is time.sleep


def test_rejects_zero_attempts() -> None:
    with pytest.raises(ValueError, match="attempts"):
        LostRacePolicy(attempts=0)
