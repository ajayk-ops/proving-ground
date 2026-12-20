# shop-api

The fictional checkout API that Proving Ground assesses, attacks and measures. Standard library only, so there are no runtime dependencies to patch. Tested on Python 3.13 (the image's version); written to 3.10 syntax but not run on older interpreters.

It is small on purpose. The interesting part is the operational surface a chaos experiment needs to observe:

| Endpoint | Purpose |
|---|---|
| `GET /healthz` | Liveness. Stays 200 while draining. |
| `GET /readyz` | Readiness. Flips to 503 the moment SIGTERM arrives, while in-flight work drains. |
| `GET /metrics` | Prometheus text format: `http_requests_total{service,code,path}`, `http_request_duration_seconds` (histogram, includes `le="0.5"` for the latency SLO), `http_requests_in_flight`, `shop_api_build_info`, `dependency_calls_total`, `dependency_retries_total`, `circuit_breaker_state`. |
| `POST /checkout` | Validated JSON order. Calls `orders-db` with per-attempt timeout, bounded retries with full-jitter backoff, an overall deadline and a circuit breaker. Writes are idempotent on `cart_id`, so retries are safe. |
| `/_faults` | **Only exists when `FAULT_INJECTION=1`** (404 otherwise). `POST {"latency_ms":300,"error_rate":0.1,"dependency_latency_ms":400,"dependency_error_rate":0.5}`, `GET`, `DELETE`. Unauthenticated: a lab switch, never enable it in production. |

Probes and `/metrics` are deliberately excluded from `http_requests_total`, so a drain-time 503 on `/readyz` never counts against the SLO.

## Run and test

```bash
cd apps/shop-api
python -m shop_api                       # listens on :8080, in-process fake orders-db
FAULT_INJECTION=1 PORT=8080 python -m shop_api
curl -s localhost:8080/healthz
curl -s -X POST localhost:8080/checkout -H 'Content-Type: application/json' \
  -d '{"cart_id":"c-1","items":[{"sku":"SKU-100","qty":2}],"amount_cents":1999}'
python -m pytest tests                   # from the repo root: python -m pytest apps/shop-api/tests
```

## Configuration (environment)

`PORT` (8080), `HOST` (0.0.0.0), `LOG_LEVEL` (INFO), `BUILD_VERSION`, `BUILD_COMMIT`, `ORDERS_DB_URL` (unset = in-process fake; `http://orders-db:8080` talks to the stub in `shop_api/stub.py`), `DEPENDENCY_TIMEOUT_MS` (300), `RETRY_ATTEMPTS` (3), `RETRY_BASE_MS` (25), `RETRY_CAP_MS` (200), `REQUEST_DEADLINE_MS` (1500), `BREAKER_FAILURE_THRESHOLD` (5), `BREAKER_RECOVERY_MS` (5000), `CHECKOUT_WORK_MS` (10), `MAX_BODY_BYTES` (16384), `SHUTDOWN_DRAIN_SECONDS` (5), `SHUTDOWN_TIMEOUT_SECONDS` (20), `FAULT_INJECTION` (`1` to enable), `FAULT_SEED`, `FAULT_LATENCY_MS`, `FAULT_ERROR_RATE`, `FAULT_DEPENDENCY_LATENCY_MS`, `FAULT_DEPENDENCY_ERROR_RATE`. Invalid values abort startup with a message naming the variable.

## Image

`docker build -t ghcr.io/example-corp/shop-api:1.4.2 .` Slim base pinned by tag, multi-stage (byte-compiled so the root filesystem can be read-only), numeric non-root user 10001, `HEALTHCHECK` via `python -m shop_api healthcheck`. Digest pinning, SBOM and signing are documented next steps, not done: see `examples/shop-api/after/GAPS.md`.
