"""Clients for the (fake) orders database.

Two interchangeable backends:

* ``FakeOrdersDB``    in-process; used by default and in unit tests.
* ``HttpOrdersClient`` talks to the ``orders-db`` stub over HTTP, so network faults injected
  by Chaos Mesh (latency, loss) hit a real socket in the kind demo.

Order creation is idempotent on ``cart_id`` (an ``Idempotency-Key``), which is what makes
retrying a write safe. Without that, retries would be a double-charge bug.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Protocol
from urllib.parse import urlsplit

from shop_api.faults import FaultInjector


class DependencyError(Exception):
    """Retryable failure: 5xx, connection reset, injected fault."""


class DependencyTimeout(DependencyError):
    """The call exceeded its per-attempt timeout."""


class DependencyRejected(Exception):
    """Non-retryable: the dependency understood and refused (4xx)."""


class OrdersBackend(Protocol):
    """What the checkout path needs from the orders database."""

    def create_order(self, cart_id: str, order: dict[str, Any], timeout: float) -> str: ...


class IdempotencyStore:
    """Bounded cart_id -> order_id map (LRU) so a retried write returns the same order."""

    def __init__(self, max_entries: int = 10_000) -> None:
        self._max = max_entries
        self._items: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()

    def get_or_create(self, key: str) -> str:
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key]
            order_id = f"ord-{uuid.uuid4().hex[:12]}"
            self._items[key] = order_id
            if len(self._items) > self._max:
                self._items.popitem(last=False)
            return order_id


class FakeOrdersDB:
    """In-process dependency whose latency and failures are driven by the FaultInjector."""

    def __init__(
        self,
        faults: FaultInjector,
        base_latency_s: float = 0.005,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._faults = faults
        self._base = base_latency_s
        self._sleep = sleep
        self._store = IdempotencyStore()

    def create_order(self, cart_id: str, order: dict[str, Any], timeout: float) -> str:
        latency = self._base + self._faults.dependency_latency_s()
        if latency > timeout:
            # A real client gives up at the timeout; it does not wait out the slow server.
            self._sleep(timeout)
            raise DependencyTimeout(f"orders-db did not answer within {timeout:.3f}s")
        self._sleep(latency)
        if self._faults.dependency_should_fail():
            raise DependencyError("orders-db returned 503 (injected)")
        return self._store.get_or_create(cart_id)


class HttpOrdersClient:
    """POST /orders to the stub. ``timeout`` bounds connect and each socket read."""

    def __init__(self, base_url: str) -> None:
        parts = urlsplit(base_url)
        if parts.scheme != "http" or not parts.hostname:
            raise ValueError("base_url must be http://host[:port]")
        self._host = parts.hostname
        self._port = parts.port or 80

    def create_order(self, cart_id: str, order: dict[str, Any], timeout: float) -> str:
        body = json.dumps({"cart_id": cart_id, "order": order}).encode()
        conn = http.client.HTTPConnection(self._host, self._port, timeout=timeout)
        try:
            conn.request(
                "POST",
                "/orders",
                body=body,
                headers={"Content-Type": "application/json", "Idempotency-Key": cart_id},
            )
            resp = conn.getresponse()
            payload = resp.read(4096)
        except TimeoutError as exc:
            raise DependencyTimeout(str(exc)) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise DependencyError(f"orders-db unreachable: {exc}") from exc
        finally:
            conn.close()
        if resp.status >= 500:
            raise DependencyError(f"orders-db returned {resp.status}")
        if resp.status >= 400:
            raise DependencyRejected(f"orders-db returned {resp.status}")
        try:
            return str(json.loads(payload)["id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise DependencyError("orders-db returned a malformed body") from exc
