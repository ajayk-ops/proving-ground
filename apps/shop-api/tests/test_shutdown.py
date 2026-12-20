"""Graceful shutdown: readiness flips first, in-flight work finishes, SIGTERM exits cleanly."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import VALID_ORDER, Client

from shop_api.app import App
from shop_api.config import Config

APP_DIR = Path(__file__).resolve().parents[1]


def test_readyz_flips_to_503_on_shutdown_but_healthz_stays_ok(make_server) -> None:
    server, client = make_server()
    assert client.json("GET", "/readyz") == (200, {"status": "ready"})
    server.app.begin_shutdown()
    assert client.json("GET", "/readyz") == (503, {"status": "draining"})
    assert client.json("GET", "/healthz")[0] == 200  # liveness must not fail during a drain
    assert "shop_api_ready 0" in client.metrics()


def test_responses_ask_clients_to_close_connections_while_draining(make_server) -> None:
    server, client = make_server()
    server.app.begin_shutdown()
    _, headers, _ = client.request("GET", "/healthz")
    assert headers.get("connection") == "close"


def test_in_flight_request_completes_during_drain(make_server) -> None:
    server, client = make_server(FAULT_INJECTION="1")
    client.json("POST", "/_faults", {"latency_ms": 400})
    result: dict[str, object] = {}

    def slow_checkout() -> None:
        result["resp"] = client.json("POST", "/checkout", VALID_ORDER)

    t = threading.Thread(target=slow_checkout)
    t.start()
    deadline = time.monotonic() + 3
    while server.app.in_flight == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.app.in_flight >= 1

    server.app.begin_shutdown()
    assert client.json("GET", "/readyz")[0] == 503  # already unready while the request runs
    assert server.app.wait_idle(5) is True
    t.join(timeout=5)
    assert result["resp"][0] == 200  # the in-flight request was not dropped


def test_wait_idle_times_out_when_a_request_is_stuck() -> None:
    app = App(Config.from_env({"HOST": "127.0.0.1"}))
    with app.track():
        assert app.wait_idle(0.05) is False
    assert app.wait_idle(0.05) is True


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_sigterm_drains_and_exits_zero() -> None:
    port = _free_port()
    env = {
        **os.environ,
        "HOST": "127.0.0.1",
        "PORT": str(port),
        "SHUTDOWN_DRAIN_SECONDS": "0.3",
        "SHUTDOWN_TIMEOUT_SECONDS": "5",
    }
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, test-only
        [sys.executable, "-m", "shop_api"],
        cwd=APP_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        client = Client(port)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                if client.request("GET", "/readyz")[0] == 200:
                    break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("server did not become ready")

        proc.send_signal(signal.SIGTERM)
        # During the drain window the server keeps answering but reports unready.
        saw_draining = False
        end = time.monotonic() + 1.5
        while time.monotonic() < end and proc.poll() is None:
            try:
                if client.request("GET", "/readyz")[0] == 503:
                    saw_draining = True
                    break
            except OSError:
                break
            time.sleep(0.02)
        assert saw_draining, "readyz never reported draining after SIGTERM"
        assert proc.wait(timeout=10) == 0
        out = proc.stdout.read()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    events = [json.loads(line)["msg"] for line in out.splitlines() if line.startswith("{")]
    assert (
        events.index("signal_received")
        < events.index("shutdown_started")
        < events.index("shutdown_complete")
    )
    assert any(
        line
        for line in out.splitlines()
        if '"shutdown_complete"' in line and '"clean":true' in line
    )
