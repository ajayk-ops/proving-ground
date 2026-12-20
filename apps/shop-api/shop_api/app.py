"""Application core: checkout logic, metrics, lifecycle state. No HTTP here.

Keeping this free of ``http.server`` makes the resilience wiring and shutdown semantics
testable without sockets.
"""

from __future__ import annotations

import logging
import platform
import random
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from shop_api.config import SERVICE_NAME, Config
from shop_api.dependency import (
    DependencyError,
    DependencyRejected,
    DependencyTimeout,
    FakeOrdersDB,
    HttpOrdersClient,
    OrdersBackend,
)
from shop_api.faults import FaultInjector, FaultState, InjectedError
from shop_api.metrics import Counter, Gauge, Histogram, Registry
from shop_api.resilience import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    DeadlineExceededError,
    RetryPolicy,
    call_with_resilience,
)

DEPENDENCY = "orders-db"
_STATE_GAUGE = {CircuitState.CLOSED: 0, CircuitState.HALF_OPEN: 1, CircuitState.OPEN: 2}
_CART_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SKU = re.compile(r"^[A-Z0-9-]{3,32}$")
MAX_ITEMS = 50
MAX_QTY = 100
MAX_AMOUNT_CENTS = 10_000_000


class ValidationError(ValueError):
    """The request body is well-formed JSON but not a valid checkout."""


def validate_checkout(payload: Any) -> dict[str, Any]:
    """Return a normalised order dict or raise ValidationError.

    Strict allow-list validation: unknown keys are rejected rather than ignored, so a typo
    never silently turns into a default.
    """
    if not isinstance(payload, dict):
        raise ValidationError("body must be a JSON object")
    unknown = set(payload) - {"cart_id", "items", "amount_cents"}
    if unknown:
        raise ValidationError(f"unknown fields: {sorted(unknown)}")
    cart_id = payload.get("cart_id")
    if not isinstance(cart_id, str) or not _CART_ID.match(cart_id):
        raise ValidationError("cart_id must match [A-Za-z0-9_-]{1,64}")
    items = payload.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise ValidationError(f"items must be a list of 1..{MAX_ITEMS} entries")
    clean_items = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"sku", "qty"}:
            raise ValidationError("each item needs exactly sku and qty")
        sku, qty = item["sku"], item["qty"]
        if not isinstance(sku, str) or not _SKU.match(sku):
            raise ValidationError("sku must match [A-Z0-9-]{3,32}")
        if isinstance(qty, bool) or not isinstance(qty, int) or not 1 <= qty <= MAX_QTY:
            raise ValidationError(f"qty must be an integer in 1..{MAX_QTY}")
        clean_items.append({"sku": sku, "qty": qty})
    amount = payload.get("amount_cents")
    if (
        isinstance(amount, bool)
        or not isinstance(amount, int)
        or not 1 <= amount <= MAX_AMOUNT_CENTS
    ):
        raise ValidationError(f"amount_cents must be an integer in 1..{MAX_AMOUNT_CENTS}")
    return {"cart_id": cart_id, "items": clean_items, "amount_cents": amount}


@dataclass
class Metrics:
    """All metric objects, created once so the hot path never does name lookups."""

    registry: Registry
    requests: Counter
    duration: Histogram
    in_flight: Gauge
    dependency_calls: Counter
    dependency_retries: Counter
    breaker_state: Gauge


def build_metrics(app: App) -> Metrics:
    reg = Registry()
    svc = ("service",)
    requests = reg.register(
        Counter(
            "http_requests_total",
            "HTTP requests by response code and route.",
            ("service", "code", "path"),
        )
    )
    duration = reg.register(
        Histogram(
            "http_request_duration_seconds", "HTTP request latency in seconds.", ("service", "path")
        )
    )
    in_flight = reg.register(
        Gauge("http_requests_in_flight", "Requests currently being served.", svc)
    )
    dep_calls = reg.register(
        Counter(
            "dependency_calls_total",
            "Outbound dependency calls by outcome.",
            ("service", "dependency", "outcome"),
        )
    )
    dep_retries = reg.register(
        Counter(
            "dependency_retries_total", "Retries issued to a dependency.", ("service", "dependency")
        )
    )
    breaker = reg.register(
        Gauge(
            "circuit_breaker_state",
            "Circuit breaker state: 0 closed, 1 half-open, 2 open.",
            ("service", "dependency"),
        )
    )
    breaker.set(0, (SERVICE_NAME, DEPENDENCY))
    ready = reg.register(
        Gauge("shop_api_ready", "1 if the instance reports ready, 0 while draining.", ())
    )
    ready.set_function(lambda: 1.0 if app.ready else 0.0)
    info = reg.register(
        Gauge(
            "shop_api_build_info",
            "Build metadata; value is always 1.",
            ("service", "version", "commit", "python_version"),
        )
    )
    info.set(
        1,
        (SERVICE_NAME, app.config.version, app.config.commit, platform.python_version()),
    )
    return Metrics(reg, requests, duration, in_flight, dep_calls, dep_retries, breaker)


class App:
    """Wires config, metrics, resilience and lifecycle together."""

    def __init__(
        self,
        config: Config,
        *,
        backend: OrdersBackend | None = None,
        logger: logging.Logger | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.config = config
        self.log = logger or logging.getLogger(SERVICE_NAME)
        self._sleep = sleep
        # Non-cryptographic: retry jitter only needs to decorrelate clients.
        self._rng = rng or random.Random()  # noqa: S311
        self.faults = FaultInjector(
            enabled=config.fault_injection,
            initial=config.fault_initial,
            seed=config.fault_seed,
            sleep=sleep,
        )
        if backend is not None:
            self.backend = backend
        elif config.orders_db_url:
            self.backend = HttpOrdersClient(config.orders_db_url)
        else:
            self.backend = FakeOrdersDB(self.faults, sleep=sleep)
        self.policy = RetryPolicy(
            max_attempts=config.retry_attempts,
            base_s=config.retry_base_s,
            cap_s=config.retry_cap_s,
            attempt_timeout_s=config.dependency_timeout_s,
            deadline_s=config.request_deadline_s,
        )
        self.breaker = CircuitBreaker(
            failure_threshold=config.breaker_failure_threshold,
            recovery_timeout_s=config.breaker_recovery_s,
            on_state_change=self._on_breaker_change,
        )
        self.draining = threading.Event()
        self.stop_requested = threading.Event()
        self._inflight = 0
        self._idle = threading.Condition()
        self.metrics = build_metrics(self)

    # ---- lifecycle -------------------------------------------------------------------------

    @property
    def ready(self) -> bool:
        """Readiness is false from the moment shutdown begins, so load balancers stop sending."""
        return not self.draining.is_set()

    def begin_shutdown(self) -> None:
        self.draining.set()

    @contextmanager
    def track(self) -> Iterator[None]:
        """Count a request as in flight for both the gauge and the drain logic."""
        with self._idle:
            self._inflight += 1
        self.metrics.in_flight.inc((SERVICE_NAME,))
        try:
            yield
        finally:
            self.metrics.in_flight.dec((SERVICE_NAME,))
            with self._idle:
                self._inflight -= 1
                if self._inflight == 0:
                    self._idle.notify_all()

    @property
    def in_flight(self) -> int:
        with self._idle:
            return self._inflight

    def wait_idle(self, timeout_s: float) -> bool:
        """Block until no request is in flight; False if ``timeout_s`` elapsed first."""
        with self._idle:
            return self._idle.wait_for(lambda: self._inflight == 0, timeout=timeout_s)

    # ---- checkout --------------------------------------------------------------------------

    def _on_breaker_change(self, old: CircuitState, new: CircuitState) -> None:
        self.metrics.breaker_state.set(_STATE_GAUGE[new], (SERVICE_NAME, DEPENDENCY))
        self.log.warning(
            "circuit_breaker_transition",
            extra={"dependency": DEPENDENCY, "from_state": old.value, "to_state": new.value},
        )

    def _dep_outcome(self, outcome: str) -> None:
        self.metrics.dependency_calls.inc((SERVICE_NAME, DEPENDENCY, outcome))

    def checkout(self, payload: Any) -> tuple[int, dict[str, Any]]:
        """Process one checkout. Returns (HTTP status, JSON body)."""
        try:
            order = validate_checkout(payload)
        except ValidationError as exc:
            return 400, {"error": "invalid_request", "detail": str(exc)}
        try:
            self.faults.apply()
        except InjectedError:
            return 500, {"error": "injected_fault"}
        if self.config.work_ms:
            self._sleep(self.config.work_ms / 1000)  # stands in for pricing/tax/inventory work
        try:
            order_id = call_with_resilience(
                lambda timeout: self.backend.create_order(order["cart_id"], order, timeout),
                breaker=self.breaker,
                policy=self.policy,
                retryable=(DependencyError,),
                rng=self._rng,
                sleep=self._sleep,
                on_retry=lambda: self.metrics.dependency_retries.inc((SERVICE_NAME, DEPENDENCY)),
            )
        except CircuitOpenError:
            self._dep_outcome("circuit_open")
            return 503, {"error": "dependency_unavailable", "detail": "circuit open"}
        except DeadlineExceededError:
            self._dep_outcome("deadline")
            return 504, {"error": "deadline_exceeded"}
        except DependencyTimeout:
            self._dep_outcome("timeout")
            return 504, {"error": "dependency_timeout"}
        except DependencyRejected:
            self._dep_outcome("rejected")
            return 502, {"error": "dependency_rejected"}
        except DependencyError:
            self._dep_outcome("error")
            return 502, {"error": "dependency_error"}
        self._dep_outcome("success")
        return 200, {"order_id": order_id, "cart_id": order["cart_id"], "status": "confirmed"}

    def faults_status(self) -> FaultState:
        return self.faults.state
