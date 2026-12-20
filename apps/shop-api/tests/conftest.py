"""Shared fixtures: put the app on sys.path and start real servers on ephemeral ports."""

from __future__ import annotations

import http.client
import json
import logging
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

# apps/shop-api has a hyphen, so it cannot be a package; tests import `shop_api` from here.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shop_api.app import App  # noqa: E402
from shop_api.config import Config  # noqa: E402
from shop_api.server import ShopServer  # noqa: E402

FAST_ENV = {
    "HOST": "127.0.0.1",
    "PORT": "0",
    "CHECKOUT_WORK_MS": "0",
    "RETRY_BASE_MS": "1",
    "RETRY_CAP_MS": "2",
    "DEPENDENCY_TIMEOUT_MS": "50",
    "SHUTDOWN_DRAIN_SECONDS": "0",
    "SHUTDOWN_TIMEOUT_SECONDS": "5",
}

VALID_ORDER = {"cart_id": "cart-1", "items": [{"sku": "SKU-100", "qty": 2}], "amount_cents": 1999}


def quiet_logger() -> logging.Logger:
    logger = logging.getLogger("shop-api-test")
    logger.handlers[:] = [logging.NullHandler()]
    logger.propagate = False
    return logger


class Client:
    """Tiny HTTP helper returning (status, headers, body)."""

    def __init__(self, port: int) -> None:
        self.port = port

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        raw: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=hdrs)
        resp = conn.getresponse()
        payload = resp.read()
        out = (resp.status, {k.lower(): v for k, v in resp.getheaders()}, payload)
        conn.close()
        return out

    def json(self, method: str, path: str, body: Any = None, **kw: Any) -> tuple[int, Any]:
        status, _, payload = self.request(method, path, body, **kw)
        return status, json.loads(payload)

    def metrics(self) -> str:
        return self.request("GET", "/metrics")[2].decode()


@pytest.fixture
def make_server() -> Iterator[Callable[..., tuple[ShopServer, Client]]]:
    """Factory: ``make_server(FAULT_INJECTION="1", ...)`` -> (server, client). Cleans up after."""
    started: list[tuple[ShopServer, threading.Thread]] = []

    def factory(**env: str) -> tuple[ShopServer, Client]:
        cfg = Config.from_env({**FAST_ENV, **env})
        app = App(cfg, logger=quiet_logger())
        server = ShopServer((cfg.host, cfg.port), app)
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        started.append((server, thread))
        return server, Client(server.server_address[1])

    yield factory
    for server, thread in started:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
