"""``orders-db`` stand-in for the kind demo: a tiny HTTP service the real app talks to.

It exists so Chaos Mesh NetworkChaos has an actual network hop to degrade. It is *not* a
database and keeps its idempotency map in memory.
"""

from __future__ import annotations

import json
import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from shop_api.dependency import IdempotencyStore

_STORE = IdempotencyStore()
_LATENCY_S = float(os.environ.get("STUB_LATENCY_MS", "5")) / 1000
_MAX_BODY = 16_384


class StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 15
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Quiet by default; the app's own logs carry the interesting signal."""

    def _send(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path in {"/healthz", "/readyz"}:
            self._send(200, {"status": "ok"})
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        length = self.headers.get("Content-Length", "")
        if self.path != "/orders" or not length.isdigit() or int(length) > _MAX_BODY:
            self._send(400, {"error": "bad_request"})
            return
        try:
            cart_id = json.loads(self.rfile.read(int(length)))["cart_id"]
            if not isinstance(cart_id, str) or not cart_id:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            self._send(400, {"error": "bad_request"})
            return
        time.sleep(_LATENCY_S)
        self._send(201, {"id": _STORE.get_or_create(cart_id)})


def main() -> int:
    # 0.0.0.0: in-cluster Service traffic; reachability is restricted by NetworkPolicy.
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), StubHandler)  # noqa: S104
    server.daemon_threads = True
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stop.wait()
    server.shutdown()
    server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
