"""Circuit breaker state machine, driven by a fake clock (no sleeping)."""

from __future__ import annotations

import pytest

from shop_api.resilience import CircuitBreaker, CircuitState


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make(threshold: int = 3, recovery: float = 10.0, probes: int = 1):
    clock = FakeClock()
    transitions: list[tuple[str, str]] = []
    breaker = CircuitBreaker(
        threshold,
        recovery,
        probes,
        clock=clock,
        on_state_change=lambda old, new: transitions.append((old.value, new.value)),
    )
    return breaker, clock, transitions


def fail(breaker: CircuitBreaker, times: int) -> None:
    for _ in range(times):
        assert breaker.allow()
        breaker.record_failure()


def test_starts_closed_and_allows() -> None:
    breaker, _, _ = make()
    assert breaker.state is CircuitState.CLOSED
    assert breaker.allow()


def test_opens_after_threshold_consecutive_failures() -> None:
    breaker, _, transitions = make(threshold=3)
    fail(breaker, 2)
    assert breaker.state is CircuitState.CLOSED
    fail(breaker, 1)
    assert breaker.state is CircuitState.OPEN
    assert transitions == [("closed", "open")]
    assert not breaker.allow()


def test_success_resets_the_consecutive_failure_count() -> None:
    breaker, _, _ = make(threshold=3)
    fail(breaker, 2)
    assert breaker.allow()
    breaker.record_success()
    fail(breaker, 2)
    assert breaker.state is CircuitState.CLOSED


def test_open_rejects_until_recovery_timeout_then_half_opens() -> None:
    breaker, clock, transitions = make(threshold=1, recovery=10)
    fail(breaker, 1)
    clock.advance(9.99)
    assert not breaker.allow()
    clock.advance(0.02)
    assert breaker.allow()  # the probe
    assert breaker.state is CircuitState.HALF_OPEN
    assert transitions == [("closed", "open"), ("open", "half_open")]


def test_half_open_allows_exactly_max_probes() -> None:
    breaker, clock, _ = make(threshold=1, recovery=1, probes=2)
    fail(breaker, 1)
    clock.advance(1)
    assert [breaker.allow() for _ in range(4)] == [True, True, False, False]


def test_successful_probe_closes_the_circuit() -> None:
    breaker, clock, transitions = make(threshold=1, recovery=1)
    fail(breaker, 1)
    clock.advance(1)
    assert breaker.allow()
    breaker.record_success()
    assert breaker.state is CircuitState.CLOSED
    assert breaker.allow()
    assert transitions[-1] == ("half_open", "closed")


def test_failed_probe_reopens_and_restarts_the_timer() -> None:
    breaker, clock, transitions = make(threshold=1, recovery=10)
    fail(breaker, 1)
    clock.advance(10)
    assert breaker.allow()
    breaker.record_failure()
    assert breaker.state is CircuitState.OPEN
    assert transitions[-1] == ("half_open", "open")
    clock.advance(9)
    assert not breaker.allow()  # timer restarted at the failed probe, not at first open
    clock.advance(1)
    assert breaker.allow()


def test_probe_slot_is_released_after_outcome() -> None:
    breaker, clock, _ = make(threshold=1, recovery=1, probes=1)
    fail(breaker, 1)
    clock.advance(1)
    assert breaker.allow()
    breaker.record_failure()  # reopen
    clock.advance(1)
    assert breaker.allow()  # a fresh probe is available, so the slot did not leak


@pytest.mark.parametrize(
    ("threshold", "recovery", "probes"),
    [(0, 1.0, 1), (1, 0.0, 1), (1, 1.0, 0), (1, -5.0, 1)],
)
def test_rejects_nonsensical_configuration(threshold: int, recovery: float, probes: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        CircuitBreaker(threshold, recovery, probes)
