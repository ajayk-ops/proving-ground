"""Opt-in fault injection so chaos demos are reproducible.

Hard rule: unless ``FAULT_INJECTION=1`` the injector is inert. ``configure`` refuses to change
anything and ``apply``/``dependency`` are no-ops, so a production deployment that forgot to
unset a stray FAULT_* variable still behaves normally. The HTTP control endpoint is only
mounted when enabled (see server.py) and is unauthenticated by design: it is a lab switch.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any


class FaultsDisabledError(RuntimeError):
    """Raised when someone tries to change faults while injection is disabled."""


class InjectedError(RuntimeError):
    """The request should fail with a 500 because a fault says so."""


@dataclass(frozen=True)
class FaultState:
    """Active fault settings. All-zero means no faults."""

    latency_ms: float = 0.0
    error_rate: float = 0.0
    dependency_latency_ms: float = 0.0
    dependency_error_rate: float = 0.0


_BOUNDS: dict[str, tuple[float, float]] = {
    "latency_ms": (0, 30_000),
    "error_rate": (0, 1),
    "dependency_latency_ms": (0, 30_000),
    "dependency_error_rate": (0, 1),
}


def validate(update: Mapping[str, Any]) -> dict[str, float]:
    """Return a clean ``{field: float}`` dict or raise ValueError (unknown key, bad type, range)."""
    clean: dict[str, float] = {}
    for key, value in update.items():
        if key not in _BOUNDS:
            raise ValueError(f"unknown fault {key!r}; allowed: {sorted(_BOUNDS)}")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{key} must be a number")
        lo, hi = _BOUNDS[key]
        if not lo <= value <= hi:
            raise ValueError(f"{key} must be within [{lo}, {hi}]")
        clean[key] = float(value)
    return clean


class FaultInjector:
    """Holds the current FaultState; thread-safe; seedable for deterministic error sequences."""

    def __init__(
        self,
        enabled: bool = False,
        initial: FaultState | None = None,
        seed: int | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.enabled = enabled
        # Non-cryptographic on purpose: this is fault scheduling, and seeding it is the feature.
        self._rng = random.Random(seed)  # noqa: S311
        self._sleep = sleep
        self._lock = threading.Lock()
        # Initial values are ignored when disabled, so stray env vars cannot hurt production.
        self._state = initial if (enabled and initial is not None) else FaultState()

    @property
    def state(self) -> FaultState:
        with self._lock:
            return self._state

    def configure(self, update: Mapping[str, Any]) -> FaultState:
        """Merge ``update`` into the active state."""
        if not self.enabled:
            raise FaultsDisabledError("fault injection is disabled (set FAULT_INJECTION=1)")
        clean = validate(update)
        with self._lock:
            self._state = FaultState(**{**asdict(self._state), **clean})
            return self._state

    def reset(self) -> FaultState:
        if not self.enabled:
            raise FaultsDisabledError("fault injection is disabled (set FAULT_INJECTION=1)")
        with self._lock:
            self._state = FaultState()
            return self._state

    def _roll(self, probability: float) -> bool:
        with self._lock:
            return probability > 0 and self._rng.random() < probability

    def apply(self) -> None:
        """Called at the top of /checkout: add latency, maybe fail the request."""
        if not self.enabled:
            return
        state = self.state
        if state.latency_ms > 0:
            self._sleep(state.latency_ms / 1000)
        if self._roll(state.error_rate):
            raise InjectedError("fault injection: synthetic 500")

    def dependency_latency_s(self) -> float:
        """Extra latency the fake dependency should add (0 when disabled)."""
        return self.state.dependency_latency_ms / 1000 if self.enabled else 0.0

    def dependency_should_fail(self) -> bool:
        return self.enabled and self._roll(self.state.dependency_error_rate)
