"""HTTP behaviour end to end against a real ThreadingHTTPServer on an ephemeral port."""

from __future__ import annotations

import re

import pytest
from conftest import VALID_ORDER

from shop_api.metrics import CONTENT_TYPE


def sample(text: str, name: str, **labels: str) -> float | None:
    """Return the value of one exposition sample, matching labels in any order."""
    for line in text.splitlines():
        if not line.startswith(name):
            continue
        m = re.match(rf"^{re.escape(name)}(?:\{{(.*)\}})? (\S+)$", line)
        if not m:
            continue
        got = dict(re.findall(r'(\w+)="((?:[^"\\]|\\.)*)"', m.group(1) or ""))
        if all(got.get(k) == v for k, v in labels.items()):
            return float(m.group(2))
    return None


def test_probes_and_basic_routes(make_server) -> None:
    _, c = make_server()
    assert c.json("GET", "/healthz") == (200, {"status": "ok"})
    assert c.json("GET", "/readyz") == (200, {"status": "ready"})
    assert c.json("GET", "/nope")[0] == 404
    status, headers, _ = c.request("GET", "/checkout")
    assert (status, headers["allow"]) == (405, "POST")


def test_checkout_happy_path_is_idempotent_per_cart(make_server) -> None:
    _, c = make_server()
    s1, b1 = c.json("POST", "/checkout", VALID_ORDER)
    s2, b2 = c.json("POST", "/checkout", VALID_ORDER)
    assert (s1, s2) == (200, 200)
    assert b1["order_id"] == b2["order_id"]  # same cart_id -> same order, so retries are safe


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"cart_id": "c", "items": [], "amount_cents": 1},
        {"cart_id": "bad id!", "items": [{"sku": "SKU-1", "qty": 1}], "amount_cents": 1},
        {"cart_id": "c", "items": [{"sku": "sku-1", "qty": 1}], "amount_cents": 1},
        {"cart_id": "c", "items": [{"sku": "SKU-1", "qty": 0}], "amount_cents": 1},
        {"cart_id": "c", "items": [{"sku": "SKU-1", "qty": True}], "amount_cents": 1},
        {"cart_id": "c", "items": [{"sku": "SKU-1", "qty": 1}], "amount_cents": -5},
        {"cart_id": "c", "items": [{"sku": "SKU-1", "qty": 1}], "amount_cents": 1, "admin": True},
    ],
)
def test_checkout_rejects_invalid_bodies(make_server, body) -> None:
    _, c = make_server()
    status, payload = c.json("POST", "/checkout", body)
    assert status == 400
    assert payload["error"] == "invalid_request"


def test_checkout_request_hygiene(make_server) -> None:
    _, c = make_server(MAX_BODY_BYTES="64")
    assert (
        c.request("POST", "/checkout", raw=b"{}", headers={"Content-Type": "text/plain"})[0] == 415
    )
    assert (
        c.request(
            "POST", "/checkout", raw=b"{not json", headers={"Content-Type": "application/json"}
        )[0]
        == 400
    )
    big = b'{"pad": "' + b"x" * 200 + b'"}'
    assert (
        c.request("POST", "/checkout", raw=big, headers={"Content-Type": "application/json"})[0]
        == 413
    )


def test_request_id_is_echoed_when_safe_and_replaced_when_not(make_server) -> None:
    _, c = make_server()
    _, h, _ = c.request("GET", "/healthz", headers={"X-Request-ID": "abc-123"})
    assert h["x-request-id"] == "abc-123"
    _, h, _ = c.request("GET", "/healthz", headers={"X-Request-ID": "bad id with spaces"})
    assert re.fullmatch(r"[0-9a-f]{32}", h["x-request-id"])


def test_metrics_exposition_has_the_required_series(make_server) -> None:
    _, c = make_server()
    c.json("POST", "/checkout", VALID_ORDER)
    c.json("POST", "/checkout", {"bad": 1})
    c.request("GET", "/does-not-exist")
    status, headers, body = c.request("GET", "/metrics")
    text = body.decode()
    assert status == 200
    assert headers["content-type"] == CONTENT_TYPE

    assert (
        sample(text, "http_requests_total", service="shop-api", code="200", path="/checkout") == 1
    )
    assert (
        sample(text, "http_requests_total", service="shop-api", code="400", path="/checkout") == 1
    )
    # Unknown URLs collapse to one label value: scanners cannot create unbounded series.
    assert sample(text, "http_requests_total", service="shop-api", code="404", path="other") == 1
    assert (
        sample(text, "http_request_duration_seconds_count", service="shop-api", path="/checkout")
        == 2
    )
    assert (
        sample(
            text,
            "http_request_duration_seconds_bucket",
            service="shop-api",
            path="/checkout",
            le="0.5",
        )
        == 2
    )
    assert (
        sample(
            text,
            "http_request_duration_seconds_bucket",
            service="shop-api",
            path="/checkout",
            le="+Inf",
        )
        == 2
    )
    assert sample(text, "http_requests_in_flight", service="shop-api") is not None
    assert sample(text, "shop_api_build_info", service="shop-api", version="1.4.2") == 1
    assert sample(text, "circuit_breaker_state", service="shop-api", dependency="orders-db") == 0


def test_probes_and_scrapes_are_not_counted_as_traffic(make_server) -> None:
    server, c = make_server()
    for path in ("/healthz", "/readyz", "/metrics"):
        c.request("GET", path)
    server.app.begin_shutdown()
    c.request("GET", "/readyz")  # a deliberate 503 must not look like an SLO error
    text = c.metrics()
    for path in ("/healthz", "/readyz", "/metrics"):
        assert sample(text, "http_requests_total", path=path) is None


def test_dependency_failures_become_5xx_then_the_breaker_opens(make_server) -> None:
    _, c = make_server(FAULT_INJECTION="1", BREAKER_FAILURE_THRESHOLD="3", RETRY_ATTEMPTS="1")
    c.json("POST", "/_faults", {"dependency_error_rate": 1.0})
    codes = [c.json("POST", "/checkout", {**VALID_ORDER, "cart_id": f"c{i}"})[0] for i in range(5)]
    assert codes[:3] == [502, 502, 502]
    assert codes[3:] == [503, 503]  # fail fast: dependency not even attempted
    text = c.metrics()
    assert sample(text, "circuit_breaker_state", dependency="orders-db") == 2
    assert sample(text, "dependency_calls_total", outcome="circuit_open") == 2
    assert sample(text, "http_requests_total", code="503", path="/checkout") == 2


def test_503_carries_retry_after(make_server) -> None:
    _, c = make_server(FAULT_INJECTION="1", BREAKER_FAILURE_THRESHOLD="1", RETRY_ATTEMPTS="1")
    c.json("POST", "/_faults", {"dependency_error_rate": 1.0})
    c.json("POST", "/checkout", VALID_ORDER)
    status, headers, _ = c.request("POST", "/checkout", VALID_ORDER)
    assert (status, headers["retry-after"]) == (503, "5")


def test_retries_mask_a_flaky_dependency(make_server) -> None:
    _, c = make_server(
        FAULT_INJECTION="1", FAULT_SEED="3", RETRY_ATTEMPTS="5", BREAKER_FAILURE_THRESHOLD="50"
    )
    c.json("POST", "/_faults", {"dependency_error_rate": 0.3})
    codes = [c.json("POST", "/checkout", {**VALID_ORDER, "cart_id": f"r{i}"})[0] for i in range(40)]
    assert codes.count(200) >= 38  # 0.3^5 per request: retries absorb nearly everything
    assert sample(c.metrics(), "dependency_retries_total", dependency="orders-db") > 0


def test_slow_dependency_times_out_as_504(make_server) -> None:
    _, c = make_server(FAULT_INJECTION="1", RETRY_ATTEMPTS="1")
    c.json("POST", "/_faults", {"dependency_latency_ms": 500})  # > 50ms test timeout
    status, body = c.json("POST", "/checkout", VALID_ORDER)
    assert (status, body["error"]) == (504, "dependency_timeout")
