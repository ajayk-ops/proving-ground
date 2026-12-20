"""Retry/backoff behaviour around the breaker. Time and randomness are injected."""

from __future__ import annotations

import random

import pytest

from shop_api.resilience import (
    CircuitBreaker,
    CircuitOpenError,
    DeadlineExceededError,
    RetryPolicy,
    backoff_delay,
    call_with_resilience,
)


class Boom(Exception):
    pass


class Nope(Exception):
    pass


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def run(fn, *, policy=None, breaker=None, ft=None, seed=1, on_retry=None):
    ft = ft or FakeTime()
    return call_with_resilience(
        fn,
        breaker=breaker or CircuitBreaker(clock=ft.clock),
        policy=policy or RetryPolicy(),
        retryable=(Boom,),
        rng=random.Random(seed),  # noqa: S311
        sleep=ft.sleep,
        clock=ft.clock,
        on_retry=on_retry,
    ), ft


def test_backoff_is_full_jitter_bounded_by_capped_exponential() -> None:
    policy = RetryPolicy(base_s=0.1, cap_s=0.5)
    rng = random.Random(7)  # noqa: S311
    for attempt, ceiling in [(1, 0.1), (2, 0.2), (3, 0.4), (4, 0.5), (9, 0.5)]:
        samples = [backoff_delay(attempt, policy, rng) for _ in range(200)]
        assert all(0 <= s <= ceiling for s in samples)
        assert max(samples) > ceiling * 0.8  # actually uses the range, not a constant


def test_success_first_try_does_not_sleep() -> None:
    (result, ft) = run(lambda timeout: "ok")
    assert result == "ok"
    assert ft.sleeps == []


def test_retries_then_succeeds_and_reports_retries() -> None:
    calls = {"n": 0}
    retries: list[int] = []

    def flaky(timeout: float) -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise Boom
        return "ok"

    (result, ft) = run(flaky, on_retry=lambda: retries.append(1))
    assert result == "ok"
    assert calls["n"] == 3
    assert len(ft.sleeps) == len(retries) == 2


def test_gives_up_after_max_attempts_and_raises_last_error() -> None:
    calls = {"n": 0}

    def always(timeout: float) -> str:
        calls["n"] += 1
        raise Boom

    with pytest.raises(Boom):
        run(always, policy=RetryPolicy(max_attempts=4))
    assert calls["n"] == 4


def test_non_retryable_error_is_not_retried_and_counts_as_healthy() -> None:
    ft = FakeTime()
    breaker = CircuitBreaker(failure_threshold=2, clock=ft.clock)
    calls = {"n": 0}

    def rejected(timeout: float) -> str:
        calls["n"] += 1
        raise Nope

    for _ in range(5):
        with pytest.raises(Nope):
            run(rejected, breaker=breaker, ft=ft)
    assert calls["n"] == 5  # one attempt each
    assert breaker.allow()  # 4xx-style errors never trip the breaker


def test_open_breaker_fails_fast_without_calling_the_dependency() -> None:
    ft = FakeTime()
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout_s=60, clock=ft.clock)
    calls = {"n": 0}

    def always(timeout: float) -> str:
        calls["n"] += 1
        raise Boom

    with pytest.raises((Boom, CircuitOpenError)):
        run(always, breaker=breaker, ft=ft)
    before = calls["n"]
    with pytest.raises(CircuitOpenError):
        run(always, breaker=breaker, ft=ft)
    assert calls["n"] == before


def test_per_attempt_timeout_never_exceeds_remaining_deadline() -> None:
    seen: list[float] = []

    def record(timeout: float) -> str:
        seen.append(timeout)
        return "ok"

    run(record, policy=RetryPolicy(attempt_timeout_s=0.3, deadline_s=0.1))
    assert seen == [pytest.approx(0.1)]


def test_deadline_stops_retrying() -> None:
    ft = FakeTime()
    policy = RetryPolicy(
        max_attempts=10, base_s=0.5, cap_s=0.5, attempt_timeout_s=0.3, deadline_s=0.2
    )

    def slow_fail(timeout: float) -> str:
        ft.now += 0.15  # each attempt burns most of the budget
        raise Boom

    with pytest.raises((Boom, DeadlineExceededError)):
        run(slow_fail, policy=policy, ft=ft)
    assert ft.now < 1.0  # bounded; did not run all 10 attempts
