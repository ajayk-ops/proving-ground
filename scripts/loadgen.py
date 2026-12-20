#!/usr/bin/env python3
"""Tiny stdlib load generator for the shop-api game days.

Closed-loop pacing: each worker issues requests at its share of --rps and slips behind if the
service slows down. That is deliberate for a demo (it never piles up unbounded work on a sick
service) but it means latency under overload is understated; do not use it for capacity tests.

A fresh TCP connection per request, on purpose: keep-alive would pin each worker to one pod, and a
pod-kill experiment would then hit the workers unevenly instead of exercising kube-proxy balancing.

Output: one JSON line per --interval seconds (the window's counts), then a final line
``{"summary": {...}}``. Client-side error ratio counts 5xx responses and transport errors
(timeouts, resets) as failures; 4xx are the caller's fault and are tracked separately.
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import random
import sys
import threading
import time
from collections import Counter
from urllib.parse import urlsplit

MAX_RPS = 2000
MAX_CONCURRENCY = 64
MAX_DURATION_S = 86_400


class Stats:
    """Thread-safe request outcome counters."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.codes: Counter[str] = Counter()
        self.latencies: list[float] = []

    def record(self, outcome: str, seconds: float) -> None:
        with self._lock:
            self.codes[outcome] += 1
            self.latencies.append(seconds)

    def snapshot_and_reset(self) -> tuple[Counter[str], list[float]]:
        with self._lock:
            codes, lats = self.codes, self.latencies
            self.codes, self.latencies = Counter(), []
            return codes, lats


def quantile(sorted_values: list[float], q: float) -> float | None:
    """Nearest-rank quantile of an already sorted list; None when empty."""
    if not sorted_values:
        return None
    index = min(len(sorted_values) - 1, max(0, math.ceil(q * len(sorted_values)) - 1))
    return sorted_values[index]


def error_ratio(codes: Counter[str]) -> float | None:
    """(5xx + transport errors) / total, or None when nothing was sent."""
    total = sum(codes.values())
    if total == 0:
        return None
    bad = sum(n for key, n in codes.items() if key == "error" or key.startswith("5"))
    return bad / total


def summarise(codes: Counter[str], lats: list[float]) -> dict:
    ordered = sorted(lats)

    def ms(value: float | None) -> float | None:
        return None if value is None else round(value * 1000, 1)

    return {
        "requests": sum(codes.values()),
        "codes": dict(sorted(codes.items())),
        "error_ratio": error_ratio(codes),
        "latency_ms": {"p50": ms(quantile(ordered, 0.5)), "p99": ms(quantile(ordered, 0.99))},
    }


def order_body(rng: random.Random, worker: int, n: int, run_id: str) -> bytes:
    """A valid checkout body with a unique cart_id so orders are never idempotent replays."""
    items = [
        {"sku": f"SKU-{rng.randint(100, 999)}", "qty": rng.randint(1, 3)}
        for _ in range(rng.randint(1, 3))
    ]
    body = {
        "cart_id": f"lg-{run_id}-{worker}-{n}",
        "items": items,
        "amount_cents": rng.randint(500, 50_000),
    }
    return json.dumps(body).encode()


def send(host: str, port: int, path: str, body: bytes, timeout: float) -> str:
    """POST once; return the status code as a string, or "error" for transport failures."""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        resp.read()
        return str(resp.status)
    except (OSError, http.client.HTTPException):
        return "error"
    finally:
        conn.close()


def worker(
    idx: int,
    args: argparse.Namespace,
    target: tuple[str, int, str],
    stats: Stats,
    stop_at: float,
    run_id: str,
) -> None:
    rng = random.Random(f"{args.seed}-{idx}")  # noqa: S311 - load shape, not security
    period = args.concurrency / args.rps
    next_at = time.monotonic() + rng.uniform(0, period)  # de-synchronise workers
    n = 0
    while next_at < stop_at:
        delay = next_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        started = time.monotonic()
        outcome = send(*target, order_body(rng, idx, n, run_id), args.timeout)
        stats.record(outcome, time.monotonic() - started)
        n += 1
        next_at += period


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--url", required=True, help="http://host[:port]/path to POST orders to")
    p.add_argument(
        "--rps", type=float, default=20.0, help="target requests per second (default 20)"
    )
    p.add_argument("--duration", type=int, default=60, help="seconds to run (default 60)")
    p.add_argument("--concurrency", type=int, default=8, help="worker threads (default 8)")
    p.add_argument("--timeout", type=float, default=2.0, help="per-request timeout seconds")
    p.add_argument("--interval", type=int, default=10, help="seconds between progress lines")
    p.add_argument("--seed", type=int, default=1, help="seed for request contents")
    p.add_argument("--summary", help="also write the final summary JSON to this file")
    args = p.parse_args(argv)
    parts = urlsplit(args.url)
    if parts.scheme != "http" or not parts.hostname:
        p.error("--url must be http://host[:port]/path (plain http; this is a lab tool)")
    if not 0 < args.rps <= MAX_RPS:
        p.error(f"--rps must be in (0, {MAX_RPS}]")
    if not 1 <= args.concurrency <= MAX_CONCURRENCY:
        p.error(f"--concurrency must be 1..{MAX_CONCURRENCY}")
    if not 1 <= args.duration <= MAX_DURATION_S:
        p.error(f"--duration must be 1..{MAX_DURATION_S}")
    if args.timeout <= 0 or args.interval < 1:
        p.error("--timeout must be > 0 and --interval >= 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    parts = urlsplit(args.url)
    target = (parts.hostname or "", parts.port or 80, parts.path or "/")
    stats = Stats()
    total: Counter[str] = Counter()
    all_lats: list[float] = []
    started = time.monotonic()
    stop_at = started + args.duration
    run_id = f"{int(time.time()):x}"
    threads = [
        threading.Thread(target=worker, args=(i, args, target, stats, stop_at, run_id), daemon=True)
        for i in range(args.concurrency)
    ]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        time.sleep(min(args.interval, max(0.05, stop_at - time.monotonic())))
        codes, lats = stats.snapshot_and_reset()
        total.update(codes)
        all_lats.extend(lats)
        line = {"t": round(time.monotonic() - started, 1), **summarise(codes, lats)}
        print(json.dumps(line), flush=True)
    for t in threads:
        t.join(timeout=args.timeout + 1)
    codes, lats = stats.snapshot_and_reset()
    total.update(codes)
    all_lats.extend(lats)
    summary = {
        "url": args.url,
        "target_rps": args.rps,
        "duration_s": args.duration,
        **summarise(total, all_lats),
    }
    print(json.dumps({"summary": summary}), flush=True)
    if args.summary:
        with open(args.summary, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
            fh.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
