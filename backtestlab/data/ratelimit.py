"""Token-bucket rate limiter and retry-with-exponential-backoff.

Both take injectable ``clock`` / ``sleep`` callables so tests run instantly and deterministically.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from backtestlab.log import get_logger

log = get_logger(__name__)

_EPS = 1e-9


class TokenBucket:
    """Allows ``rate`` acquisitions per second with bursts of up to ``capacity``.

    The default capacity of 1 spaces requests evenly (~333 ms apart at 3/s), which never trips
    a per-second limit regardless of where the server's one-second windows start.
    """

    def __init__(
        self,
        rate: float,
        capacity: float = 1.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate <= 0 or capacity < 1:
            raise ValueError("rate must be > 0 and capacity >= 1")
        self.rate = rate
        self.capacity = capacity
        self._clock = clock
        self._sleep = sleep
        self._tokens = capacity
        self._last = clock()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = self._clock()
        self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
        self._last = now

    def acquire(self) -> float:
        """Block until a token is available; return the seconds spent waiting."""
        waited = 0.0
        with self._lock:
            while True:
                self._refill()
                if self._tokens >= 1 - _EPS:  # tolerate float drift in the refill
                    self._tokens = max(0.0, self._tokens - 1)
                    return waited
                delay = (1 - self._tokens) / self.rate
                self._sleep(delay)
                waited += delay


@dataclass(frozen=True)
class Backoff:
    """Exponential backoff: ``base * factor**attempt`` capped at ``max_delay``, plus jitter."""

    retries: int = 5
    base: float = 1.0
    factor: float = 2.0
    max_delay: float = 30.0
    jitter: float = 0.1

    def delay(self, attempt: int) -> float:
        d = min(self.max_delay, self.base * self.factor**attempt)
        return d * (1 + random.uniform(0, self.jitter))


def call_with_retry[T](
    fn: Callable[[], T],
    *,
    is_retryable: Callable[[BaseException], bool],
    backoff: Backoff = Backoff(),
    sleep: Callable[[float], None] = time.sleep,
    describe: str = "request",
) -> T:
    """Call ``fn``; on a retryable error wait and retry up to ``backoff.retries`` times."""
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as exc:
            if attempt >= backoff.retries or not is_retryable(exc):
                raise
            delay = backoff.delay(attempt)
            log.warning(
                "retrying",
                what=describe,
                attempt=attempt + 1,
                of=backoff.retries,
                delay_s=round(delay, 2),
                error=f"{type(exc).__name__}: {exc}",
            )
            sleep(delay)
            attempt += 1
