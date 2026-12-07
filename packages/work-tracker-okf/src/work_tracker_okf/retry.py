"""One bounded retry policy for a mutation that lost a race.

The policy knows nothing about what it retries: the caller's `retryable`
predicate decides which results lost a race before any effect, and everything
else comes back unchanged on the first attempt.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LostRacePolicy:
    """How many times to attempt, and how long to wait between attempts.

    The delay after attempt `n` (0-based) is `base_delay * 2**n` seconds.
    """

    attempts: int = 3
    base_delay: float = 0.05
    sleep: Callable[[float], None] = time.sleep

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError(f"attempts must be at least 1, got {self.attempts}")


LOST_RACE: LostRacePolicy = LostRacePolicy()


def bounded_retry[T](
    attempt: Callable[[int], T],
    retryable: Callable[[T], bool],
    policy: LostRacePolicy = LOST_RACE,
) -> T:
    """Call `attempt` with a 0-based index until its result is not retryable.

    Returns that result, or the last one once `policy.attempts` calls have been
    made. Never sleeps after the last call.
    """
    index = 0
    result = attempt(index)
    while index + 1 < policy.attempts and retryable(result):
        policy.sleep(policy.base_delay * 2**index)
        index += 1
        result = attempt(index)
    return result
