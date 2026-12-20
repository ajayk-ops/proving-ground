"""Resilience primitives for outbound calls: circuit breaker, jittered retry, overall deadline.

Everything time- or randomness-dependent is injected (clock, sleep, rng) so the state
machine and backoff maths are unit-testable without sleeping.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TypeVar

T = TypeVar("T")


class CircuitState(StrEnum):
    """Nygard's three states. The numeric gauge encoding lives in app.py."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(RuntimeError):
    """The breaker rejected the call without attempting it (fail fast)."""


class DeadlineExceededError(RuntimeError):
    """The overall request budget ran out before an attempt could succeed."""


class CircuitBreaker:
    """Consecutive-failure breaker with a single half-open probe.

    CLOSED    -> OPEN       after ``failure_threshold`` consecutive failures
    OPEN      -> HALF_OPEN  once ``recovery_timeout_s`` has elapsed (lazily, on the next call)
    HALF_OPEN -> CLOSED     if the probe succeeds
    HALF_OPEN -> OPEN       if the probe fails (timer restarts)

    Every ``allow() is True`` must be paired with exactly one ``record_success`` or
    ``record_failure``; otherwise a half-open probe slot would leak and the breaker would
    stay stuck rejecting calls.
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout_s: float = 5.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
        on_state_change: Callable[[CircuitState, CircuitState], None] | None = None,
    ) -> None:
        if failure_threshold < 1 or half_open_max_calls < 1 or recovery_timeout_s <= 0:
            raise ValueError("thresholds must be positive")
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s
        self.half_open_max_calls = half_open_max_calls
        self._clock = clock
        self._on_change = on_state_change
        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._probes = 0

    @property
    def state(self) -> CircuitState:
        """Current state. An expired OPEN reads as OPEN until a call arrives to probe it."""
        with self._lock:
            return self._state

    def _transition(self, new: CircuitState) -> tuple[CircuitState, CircuitState] | None:
        old, self._state = self._state, new
        return (old, new) if old is not new else None

    def _notify(self, change: tuple[CircuitState, CircuitState] | None) -> None:
        # Called outside the lock so a slow callback (logging, metrics) cannot stall callers.
        if change and self._on_change:
            self._on_change(*change)

    def allow(self) -> bool:
        """Return True if a call may proceed."""
        change = None
        with self._lock:
            if self._state is CircuitState.CLOSED:
                return True
            if self._state is CircuitState.OPEN:
                if self._clock() - self._opened_at < self.recovery_timeout_s:
                    return False
                change = self._transition(CircuitState.HALF_OPEN)
                self._probes = 0
            if self._probes >= self.half_open_max_calls:
                allowed = False
            else:
                self._probes += 1
                allowed = True
        self._notify(change)
        return allowed

    def record_success(self) -> None:
        change = None
        with self._lock:
            self._failures = 0
            if self._state is CircuitState.HALF_OPEN:
                self._probes = 0
                change = self._transition(CircuitState.CLOSED)
        self._notify(change)

    def record_failure(self) -> None:
        change = None
        with self._lock:
            if self._state is CircuitState.HALF_OPEN:
                self._probes = 0
                self._opened_at = self._clock()
                change = self._transition(CircuitState.OPEN)
            elif self._state is CircuitState.CLOSED:
                self._failures += 1
                if self._failures >= self.failure_threshold:
                    self._opened_at = self._clock()
                    change = self._transition(CircuitState.OPEN)
        self._notify(change)


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retries with exponential backoff and full jitter."""

    max_attempts: int = 3
    base_s: float = 0.025
    cap_s: float = 0.2
    attempt_timeout_s: float = 0.3
    deadline_s: float = 1.5


def backoff_delay(attempt: int, policy: RetryPolicy, rng: random.Random) -> float:
    """Full-jitter delay before retry number ``attempt`` (1-based).

    Full jitter (uniform in [0, min(cap, base * 2^(attempt-1))]) spreads synchronized
    clients better than fixed or equal-jitter backoff, which matters when a dependency
    recovers and every pod retries at once.
    """
    ceiling = min(policy.cap_s, policy.base_s * (2 ** (attempt - 1)))
    return rng.uniform(0.0, ceiling)


def call_with_resilience(
    fn: Callable[[float], T],
    *,
    breaker: CircuitBreaker,
    policy: RetryPolicy,
    retryable: tuple[type[BaseException], ...],
    rng: random.Random,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    on_retry: Callable[[], None] | None = None,
) -> T:
    """Run ``fn(timeout_s)`` under the breaker, retrying ``retryable`` errors.

    Non-retryable exceptions propagate immediately and count as a *successful* dependency
    interaction (a 4xx means the dependency is healthy and we sent a bad request).
    """
    start = clock()
    last: BaseException | None = None
    for attempt in range(1, policy.max_attempts + 1):
        remaining = policy.deadline_s - (clock() - start)
        if remaining <= 0:
            raise DeadlineExceededError("request deadline exhausted") from last
        if not breaker.allow():
            raise CircuitOpenError("circuit open") from last
        try:
            result = fn(min(policy.attempt_timeout_s, remaining))
        except retryable as exc:
            breaker.record_failure()
            last = exc
            if attempt == policy.max_attempts:
                raise
            delay = backoff_delay(attempt, policy, rng)
            if delay >= policy.deadline_s - (clock() - start):
                # Sleeping would blow the budget; fail now rather than burn the caller's time.
                raise
            if on_retry:
                on_retry()
            sleep(delay)
        except BaseException:
            breaker.record_success()
            raise
        else:
            breaker.record_success()
            return result
    raise AssertionError("unreachable")  # pragma: no cover - loop always returns or raises
