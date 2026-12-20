"""HTTP surface, signal handling and the graceful-shutdown sequence."""

from __future__ import annotations

import json
import re
import signal
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from shop_api import jsonlog
from shop_api.app import App
from shop_api.config import SERVICE_NAME, Config
from shop_api.faults import FaultsDisabledError, validate
from shop_api.metrics import CONTENT_TYPE

# Probes and scrapes are not user traffic. Counting them would let kubelet restarts or a 503
# from /readyz during a deliberate drain show up as SLO errors.
UNINSTRUMENTED = frozenset({"/healthz", "/readyz", "/metrics"})
# Route labels come from this closed set: an attacker scanning random URLs must not be able to
# mint unbounded Prometheus label values.
KNOWN_ROUTES = frozenset({"/checkout", "/_faults"}) | UNINSTRUMENTED
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class ShopServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that carries the App for its handlers."""

    daemon_threads = (
        True  # we do our own in-flight accounting; do not block exit on idle keep-alives
    )
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, address: tuple[str, int], app: App) -> None:
        self.app = app
        super().__init__(address, Handler)

    def drain_and_stop(self) -> bool:
        """Graceful shutdown. Returns True if every in-flight request finished in time.

        Order matters:
        1. flip /readyz to 503 so the endpoint controller stops routing new traffic;
        2. keep serving for ``shutdown_drain_s`` because endpoint removal is eventually
           consistent and some requests are already on the wire;
        3. stop accepting, then wait for in-flight requests to complete.
        """
        app = self.app
        app.log.info("shutdown_started", extra={"in_flight": app.in_flight})
        app.begin_shutdown()
        time.sleep(app.config.shutdown_drain_s)
        self.shutdown()
        clean = app.wait_idle(app.config.shutdown_timeout_s)
        self.server_close()
        app.log.info("shutdown_complete", extra={"clean": clean, "in_flight": app.in_flight})
        return clean


class Handler(BaseHTTPRequestHandler):
    """Routes requests to the App and records metrics and access logs."""

    protocol_version = "HTTP/1.1"
    timeout = 15  # reap idle keep-alive connections
    server_version = SERVICE_NAME
    sys_version = ""  # do not advertise the Python version

    def version_string(self) -> str:
        return SERVICE_NAME

    server: ShopServer

    # ---- plumbing --------------------------------------------------------------------------

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Silence the default stderr access log; we emit structured logs instead."""

    @property
    def app(self) -> App:
        return self.server.app

    def _send_json(
        self, status: int, body: dict[str, Any], headers: dict[str, str] | None = None
    ) -> None:
        self._send(status, json.dumps(body).encode(), "application/json", headers)

    def _send(
        self, status: int, data: bytes, ctype: str, headers: dict[str, str] | None = None
    ) -> None:
        self._status = status
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Request-ID", self._request_id)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if self.app.draining.is_set():
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> Any:
        """Parse the JSON body, or send an error response and return the sentinel ``_FAILED``."""
        if (self.headers.get("Content-Type") or "").split(";")[
            0
        ].strip().lower() != "application/json":
            self._send_json(415, {"error": "unsupported_media_type"})
            return _FAILED
        length_header = self.headers.get("Content-Length")
        if length_header is None or not length_header.isdigit():
            self._send_json(411, {"error": "length_required"})
            return _FAILED
        length = int(length_header)
        if length > self.app.config.max_body_bytes:
            # Close without reading the body: we will not buffer what we have rejected.
            self.close_connection = True
            self._send_json(413, {"error": "payload_too_large"})
            return _FAILED
        raw = self.rfile.read(length)
        try:
            return json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            self._send_json(400, {"error": "invalid_json"})
            return _FAILED

    # ---- routing ---------------------------------------------------------------------------

    def _handle(self) -> None:
        started = time.perf_counter()
        path = urlsplit(self.path).path
        supplied = self.headers.get("X-Request-ID", "")
        self._request_id = supplied if _REQUEST_ID.match(supplied) else uuid.uuid4().hex
        self._status = 500
        with self.app.track():
            try:
                self._route(path)
            except (BrokenPipeError, ConnectionResetError):
                self._status = 499  # client went away; nothing to send
                self.close_connection = True
            except Exception:
                self.app.log.exception("unhandled_error", extra={"request_id": self._request_id})
                self._send_json(500, {"error": "internal_error"})
        elapsed = time.perf_counter() - started
        route = path if path in KNOWN_ROUTES else "other"
        if path not in UNINSTRUMENTED:
            m = self.app.metrics
            m.requests.inc((SERVICE_NAME, str(self._status), route))
            m.duration.observe(elapsed, (SERVICE_NAME, route))
        probe = path in UNINSTRUMENTED
        log = self.app.log.debug if probe else self.app.log.info
        log(
            "request",
            extra={
                "request_id": self._request_id,
                "method": self.command,
                "path": route,
                "status": self._status,
                "duration_ms": round(elapsed * 1000, 2),
            },
        )

    def _healthz(self) -> None:
        self._send_json(200, {"status": "ok"})

    def _readyz(self) -> None:
        if self.app.ready:
            self._send_json(200, {"status": "ready"})
        else:
            self._send_json(503, {"status": "draining"})

    def _metrics(self) -> None:
        self._send(200, self.app.metrics.registry.render().encode(), CONTENT_TYPE)

    def _checkout(self) -> None:
        payload = self._read_json()
        if payload is _FAILED:
            return
        status, body = self.app.checkout(payload)
        self._send_json(status, body, {"Retry-After": "5"} if status == 503 else None)

    def _route(self, path: str) -> None:
        if path == "/_faults" and self.app.faults.enabled:
            self._route_faults(self.command)
            return
        routes = {
            "/healthz": ("GET", self._healthz),
            "/readyz": ("GET", self._readyz),
            "/metrics": ("GET", self._metrics),
            "/checkout": ("POST", self._checkout),
        }
        route = routes.get(path)
        if route is None:
            self._send_json(404, {"error": "not_found"})
        elif route[0] != self.command:
            self._send_json(405, {"error": "method_not_allowed"}, {"Allow": route[0]})
        else:
            route[1]()

    def _route_faults(self, method: str) -> None:
        faults = self.app.faults
        if method == "GET":
            self._send_json(200, faults.state.__dict__)
        elif method == "DELETE":
            self._send_json(200, faults.reset().__dict__)
        elif method in {"POST", "PUT"}:
            payload = self._read_json()
            if payload is _FAILED:
                return
            try:
                if not isinstance(payload, dict):
                    raise ValueError("body must be a JSON object")
                state = faults.configure(validate(payload))
            except ValueError as exc:
                self._send_json(400, {"error": "invalid_faults", "detail": str(exc)})
            except FaultsDisabledError:  # defensive: route is only mounted when enabled
                self._send_json(404, {"error": "not_found"})
            else:
                self.app.log.warning("faults_configured", extra={"faults": state.__dict__})
                self._send_json(200, state.__dict__)
        else:
            self._send_json(
                405, {"error": "method_not_allowed"}, {"Allow": "GET, POST, PUT, DELETE"}
            )

    do_GET = do_POST = do_PUT = do_DELETE = _handle  # noqa: N815


_FAILED = object()


def run(config: Config | None = None) -> int:
    """Start the server and block until SIGTERM/SIGINT; return the process exit code."""
    config = config or Config.from_env()
    logger = jsonlog.configure(SERVICE_NAME, config.log_level)
    app = App(config, logger=logger)
    server = ShopServer((config.host, config.port), app)
    port = server.server_address[1]

    def request_stop(signum: int, _frame: object) -> None:
        # Signal handlers must stay tiny: set a flag, let the main thread do the work.
        app.stop_requested.set()
        logger.info("signal_received", extra={"signal": signal.Signals(signum).name})

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.1}, name="http", daemon=True
    )
    thread.start()
    logger.info(
        "listening",
        extra={
            "port": port,
            "version": config.version,
            "fault_injection": config.fault_injection,
            "dependency": config.orders_db_url or "in-process-fake",
        },
    )
    if config.fault_injection:
        logger.warning(
            "fault_injection_enabled", extra={"note": "lab use only; /_faults is unauthenticated"}
        )

    app.stop_requested.wait()
    clean = server.drain_and_stop()
    thread.join(timeout=5)
    return 0 if clean else 1
