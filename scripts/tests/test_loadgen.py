"""loadgen: pure helpers, argument validation, and a short real run against shop-api."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import loadgen
import pytest

REPO = Path(__file__).resolve().parents[2]


def test_quantile_nearest_rank() -> None:
    values = [float(i) for i in range(1, 101)]
    assert loadgen.quantile(values, 0.5) == 50.0
    assert loadgen.quantile(values, 0.99) == 99.0
    assert loadgen.quantile([], 0.5) is None
    assert loadgen.quantile([7.0], 0.99) == 7.0


def test_error_ratio_counts_5xx_and_transport_errors_but_not_4xx() -> None:
    codes = Counter({"200": 90, "400": 4, "503": 3, "error": 3})
    assert loadgen.error_ratio(codes) == pytest.approx(0.06)
    assert loadgen.error_ratio(Counter()) is None


@pytest.mark.parametrize(
    "argv",
    [
        ["--url", "https://x/y"],  # lab tool: plain http only
        ["--url", "http://x/y", "--rps", "0"],
        ["--url", "http://x/y", "--rps", "99999"],
        ["--url", "http://x/y", "--concurrency", "0"],
        ["--url", "http://x/y", "--duration", "0"],
        ["--url", "ftp://x/y"],
        [],
    ],
)
def test_parse_args_rejects_bad_input(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        loadgen.parse_args(argv)


def test_order_bodies_are_valid_for_shop_api_and_unique() -> None:
    import random

    from shop_api.app import validate_checkout

    rng = random.Random(1)  # noqa: S311
    bodies = [loadgen.order_body(rng, 0, n, "t") for n in range(50)]
    for raw in bodies:
        validate_checkout(json.loads(raw))
    assert len({json.loads(b)["cart_id"] for b in bodies}) == 50


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_short_run_against_a_live_shop_api(tmp_path) -> None:
    port = _free_port()
    env = {
        **os.environ,
        "HOST": "127.0.0.1",
        "PORT": str(port),
        "CHECKOUT_WORK_MS": "1",
        "LOG_LEVEL": "ERROR",
    }
    server = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "shop_api"],
        cwd=REPO / "apps" / "shop-api",
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        summary_file = tmp_path / "summary.json"
        rc = loadgen.main(
            ["--url", f"http://127.0.0.1:{port}/checkout", "--rps", "40", "--duration", "2",
             "--concurrency", "4", "--interval", "1", "--summary", str(summary_file)]
        )  # fmt: skip
        assert rc == 0
        summary = json.loads(summary_file.read_text())
        assert 40 <= summary["requests"] <= 100  # ~80 expected; wide band keeps CI stable
        assert summary["codes"] == {"200": summary["requests"]}
        assert summary["error_ratio"] == 0.0
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_transport_errors_are_counted_not_raised(tmp_path) -> None:
    summary_file = tmp_path / "s.json"
    rc = loadgen.main(
        ["--url", f"http://127.0.0.1:{_free_port()}/checkout", "--rps", "20", "--duration", "1",
         "--concurrency", "2", "--timeout", "0.5", "--summary", str(summary_file)]
    )  # fmt: skip
    summary = json.loads(summary_file.read_text())
    assert rc == 0
    assert summary["codes"] == {"error": summary["requests"]}
    assert summary["error_ratio"] == 1.0
