from __future__ import annotations

import pytest
from kiteconnect import exceptions as kex
from requests import exceptions as rex

from backtestlab.data.kite_fetcher import is_retryable
from backtestlab.data.ratelimit import Backoff, TokenBucket, call_with_retry
from backtestlab.tests.data.conftest import FakeClock


def test_bucket_spaces_requests(clock: FakeClock) -> None:
    bucket = TokenBucket(3.0, clock=clock, sleep=clock.sleep)
    for _ in range(10):
        bucket.acquire()
    # First is free, then one every 1/3 s: 9 waits.
    assert clock.t == pytest.approx(3.0)
    assert len(clock.sleeps) == 9


@pytest.mark.parametrize(("capacity", "max_per_second"), [(1, 3), (3, 5)])
def test_bucket_requests_in_any_one_second_window(
    clock: FakeClock, capacity: int, max_per_second: int
) -> None:
    bucket = TokenBucket(3.0, capacity=capacity, clock=clock, sleep=clock.sleep)
    stamps = []
    for _ in range(30):
        bucket.acquire()
        stamps.append(clock.t)
    worst = max(sum(1 for s in stamps[i:] if s < t + 1.0 - 1e-6) for i, t in enumerate(stamps))
    # capacity 1 (the default) never exceeds the rate; a burst capacity adds to it.
    assert worst == max_per_second


def test_bucket_refills_after_idle(clock: FakeClock) -> None:
    bucket = TokenBucket(2.0, capacity=2, clock=clock, sleep=clock.sleep)
    bucket.acquire()
    bucket.acquire()
    clock.t += 5.0  # idle: refills, but only up to capacity
    assert bucket.acquire() == 0.0
    assert bucket.acquire() == 0.0
    assert bucket.acquire() == pytest.approx(0.5)


def test_bucket_validation() -> None:
    with pytest.raises(ValueError, match="rate"):
        TokenBucket(0)


def test_retry_then_success(clock: FakeClock) -> None:
    calls = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise kex.NetworkException("Too many requests", code=429)
        return "ok"

    out = call_with_retry(
        flaky,
        is_retryable=is_retryable,
        backoff=Backoff(retries=5, base=1, factor=2, jitter=0),
        sleep=clock.sleep,
    )
    assert out == "ok"
    assert clock.sleeps == [1, 2]  # exponential


def test_retry_gives_up(clock: FakeClock) -> None:
    def always() -> None:
        raise kex.NetworkException("Too many requests", code=429)

    with pytest.raises(kex.NetworkException):
        call_with_retry(
            always,
            is_retryable=is_retryable,
            backoff=Backoff(retries=3, jitter=0),
            sleep=clock.sleep,
        )
    assert len(clock.sleeps) == 3
    assert clock.sleeps == sorted(clock.sleeps)


def test_backoff_cap() -> None:
    b = Backoff(base=1, factor=10, max_delay=5, jitter=0)
    assert [b.delay(i) for i in range(3)] == [1, 5, 5]


@pytest.mark.parametrize(
    ("exc", "retry"),
    [
        (kex.NetworkException("Too many requests", code=429), True),
        (kex.GeneralException("rate", code=429), True),
        (kex.GeneralException("bad gateway", code=502), True),
        (kex.DataException("bad", code=502), True),
        (rex.ConnectionError("reset"), True),
        (rex.Timeout("slow"), True),
        (kex.TokenException("expired", code=403), False),
        (kex.InputException("bad range", code=400), False),
        (kex.GeneralException("nope", code=400), False),
        (ValueError("x"), False),
    ],
)
def test_is_retryable(exc: Exception, retry: bool) -> None:
    assert is_retryable(exc) is retry


def test_token_errors_not_retried(clock: FakeClock) -> None:
    calls = []

    def expired() -> None:
        calls.append(1)
        raise kex.TokenException("expired", code=403)

    with pytest.raises(kex.TokenException):
        call_with_retry(expired, is_retryable=is_retryable, sleep=clock.sleep)
    assert len(calls) == 1
    assert clock.sleeps == []
