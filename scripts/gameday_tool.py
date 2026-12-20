#!/usr/bin/env python3
"""Helpers for scripts/gameday.sh, kept in Python so JSON, URL-encoding and PromQL templating
are not done with shell string surgery.

Subcommands (all print to stdout; non-zero exit on bad input):

  meta MANIFEST KEY              annotation value (key without the provingground.dev/ prefix)
  query SERVICE_YAML SLO WINDOW  PromQL error ratio for the SLO over WINDOW (e.g. 60s)
  budget SERVICE_YAML SLO        allowed error ratio (1 - objective/100)
  urlencode TEXT                 percent-encode for a Prometheus HTTP API query string
  scalar                         Prometheus /api/v1/query response on stdin -> value or nan
  exceeds VALUE THRESHOLD        exit 0 if VALUE > THRESHOLD (nan never exceeds)
  max A B                        larger of two values, ignoring nan
  obs FILE EVENT                 append {"time","event"} as one JSON line
  result ...                     build the experiment-result JSON, see `result --help`
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

ANNOTATION_PREFIX = "provingground.dev/"
MAX_YAML_BYTES = 1_000_000
_DURATION = re.compile(r"^(\d+)([smhd])$")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86_400}


def load_yaml_docs(path: str) -> list[Any]:
    """safe_load_all with a size cap; these files are in-repo but the habit is cheap."""
    file = Path(path)
    if file.stat().st_size > MAX_YAML_BYTES:
        raise ValueError(f"{path} is larger than {MAX_YAML_BYTES} bytes")
    with file.open(encoding="utf-8") as fh:
        return [d for d in yaml.safe_load_all(fh) if d]


def annotations(manifest: str) -> dict[str, str]:
    doc = load_yaml_docs(manifest)[0]
    raw = (doc.get("metadata") or {}).get("annotations") or {}
    return {
        k[len(ANNOTATION_PREFIX) :]: str(v)
        for k, v in raw.items()
        if k.startswith(ANNOTATION_PREFIX)
    }


def slo_entry(service_yaml: str, slo: str) -> dict[str, Any]:
    doc = load_yaml_docs(service_yaml)[0]
    for entry in (doc.get("spec") or {}).get("slos") or []:
        if entry.get("name") == slo:
            return entry
    raise KeyError(f"SLO {slo!r} not found in {service_yaml}")


def window_seconds(text: str) -> int:
    m = _DURATION.match(text)
    if not m:
        raise ValueError(f"bad duration {text!r}; expected e.g. 30s, 5m, 1h, 30d")
    return int(m.group(1)) * _UNIT_SECONDS[m.group(2)]


def error_budget_ratio(service_yaml: str, slo: str) -> float:
    return round(1 - float(slo_entry(service_yaml, slo)["objective"]) / 100, 10)


def sli_query(service_yaml: str, slo: str, window: str) -> str:
    """The SLO's own errorRatio expression with {window} substituted: one source of truth."""
    window_seconds(window)  # validate before it is spliced into PromQL
    return str(slo_entry(service_yaml, slo)["sli"]["errorRatio"]).replace("{window}", window)


def parse_scalar(payload: str) -> float:
    """Value of a Prometheus instant-query response; nan when empty or not a success."""
    try:
        doc = json.loads(payload)
        if doc.get("status") != "success":
            return math.nan
        result = doc["data"]["result"]
        return float(result[0]["value"][1]) if result else math.nan
    except (ValueError, KeyError, IndexError, TypeError):
        return math.nan


def to_float(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return math.nan


def utc_now() -> str:
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def budget_consumed_pct(
    window_error_ratio: float, budget_ratio: float, duration_s: float, slo_window_s: float
) -> float:
    """Share of the SLO window's error budget burned by the experiment, in percent.

    burn_rate = observed ratio / allowed ratio; consuming that for ``duration_s`` of a
    ``slo_window_s`` window burns burn_rate * duration_s / slo_window_s of the budget. Assumes
    traffic during the experiment is representative of the whole window (the same assumption
    the burn-rate alert thresholds make: 14.4x for 1h = 2% of 30d).
    """
    if budget_ratio <= 0 or math.isnan(window_error_ratio):
        return 0.0
    return round(100 * (window_error_ratio / budget_ratio) * duration_s / slo_window_s, 3)


def build_result(
    *,
    meta: dict[str, str],
    service: str,
    slo: dict[str, Any],
    started: str,
    ended: str,
    duration_s: float,
    window_error_ratio: float,
    peak_error_ratio: float,
    aborted: bool,
    observations: list[dict[str, str]],
) -> dict[str, Any]:
    """Assemble the experiment-result JSON. Pure: the verdict is arithmetic, not opinion."""
    max_ratio = float(meta["max-error-ratio"])
    budget = round(1 - float(slo["objective"]) / 100, 10)
    consumed = budget_consumed_pct(
        window_error_ratio, budget, duration_s, window_seconds(slo["window"])
    )
    if aborted:
        outcome = "aborted"
    elif not math.isnan(window_error_ratio) and window_error_ratio <= max_ratio:
        outcome = "hypothesis_confirmed"
    else:
        outcome = "hypothesis_refuted"
    nan_ratio = math.isnan(window_error_ratio)
    ratio_txt = "n/a (no traffic data)" if nan_ratio else f"{window_error_ratio:.4%}"
    peak = 0.0 if math.isnan(peak_error_ratio) else peak_error_ratio
    findings = [
        f"{slo['name']} error ratio over the experiment window: {ratio_txt} "
        f"(hypothesis threshold {max_ratio:.4%}).",
        f"Peak 1m error ratio sampled every 10s: {peak:.4%}.",
        f"Estimated {consumed}% of the {slo['window']} error budget consumed, "
        "assuming traffic stays representative.",
    ]
    if aborted:
        abort_at = float(meta["abort-error-ratio"])
        findings.append(
            f"Aborted automatically: 1m error ratio crossed the {abort_at:.0%} abort threshold."
        )
    follow_ups: list[dict[str, str]] = []
    if outcome != "hypothesis_confirmed":
        start = datetime.strptime(started, "%Y-%m-%dT%H:%M:%SZ")  # noqa: DTZ007 - Z-suffixed UTC by construction
        follow_ups.append(
            {
                "id": "AI-1",
                "type": "mitigate",
                "summary": f"Triage why {meta['experiment']} missed its hypothesis.",
                "owner_role": "service-owner",
                "due": (start + timedelta(days=14)).strftime("%Y-%m-%d"),
                "priority": "P2",
            }
        )
    return {
        "experiment": meta["experiment"],
        "service": service,
        "synthetic": False,
        "hypothesis": meta["hypothesis"],
        "steady_state": {"slo": slo["name"], "threshold": meta["steady-state"]},
        "started": started,
        "ended": ended,
        "injected": meta["injected"],
        "observations": observations,
        "outcome": outcome,
        "impact": {
            "peak_error_ratio": round(peak, 6),
            "duration_minutes": round(duration_s / 60, 1),
            "slo_budget_consumed_pct": consumed,
        },
        "findings": findings,
        "follow_ups": follow_ups,
    }


def read_observations(path: str) -> list[dict[str, str]]:
    file = Path(path)
    if not file.exists():
        return []
    rows = []
    for line in file.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            rows.append({"time": str(row["time"]), "event": str(row["event"])})
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, nargs in [
        ("meta", 2),
        ("query", 3),
        ("budget", 2),
        ("urlencode", 1),
        ("exceeds", 2),
        ("max", 2),
        ("obs", 2),
    ]:
        sp = sub.add_parser(name)
        sp.add_argument("args", nargs=nargs)
    sub.add_parser("scalar")
    r = sub.add_parser("result")
    r.add_argument("--manifest", required=True)
    r.add_argument("--service-file", required=True)
    r.add_argument("--started", required=True)
    r.add_argument("--ended", required=True)
    r.add_argument("--duration-seconds", type=float, required=True)
    r.add_argument("--window-error-ratio", default="nan")
    r.add_argument("--peak-error-ratio", default="nan")
    r.add_argument("--aborted", action="store_true")
    r.add_argument("--observations", required=True)
    ns = p.parse_args(argv)

    try:
        if ns.cmd == "meta":
            print(annotations(ns.args[0])[ns.args[1]])
        elif ns.cmd == "query":
            print(sli_query(*ns.args))
        elif ns.cmd == "budget":
            print(error_budget_ratio(*ns.args))
        elif ns.cmd == "urlencode":
            print(quote(ns.args[0], safe=""))
        elif ns.cmd == "scalar":
            value = parse_scalar(sys.stdin.read())
            print("nan" if math.isnan(value) else repr(value))
        elif ns.cmd == "exceeds":
            value, threshold = to_float(ns.args[0]), to_float(ns.args[1])
            return 0 if value > threshold else 1  # nan compares False -> 1
        elif ns.cmd == "max":
            a, b = to_float(ns.args[0]), to_float(ns.args[1])
            best = b if math.isnan(a) else a if math.isnan(b) else max(a, b)
            print("nan" if math.isnan(best) else repr(best))
        elif ns.cmd == "obs":
            row = {"time": utc_now(), "event": ns.args[1]}
            with open(ns.args[0], "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        elif ns.cmd == "result":
            meta = annotations(ns.manifest)
            doc = load_yaml_docs(ns.service_file)[0]
            result = build_result(
                meta=meta,
                service=doc["metadata"]["name"],
                slo=slo_entry(ns.service_file, meta["slo"]),
                started=ns.started,
                ended=ns.ended,
                duration_s=ns.duration_seconds,
                window_error_ratio=to_float(ns.window_error_ratio),
                peak_error_ratio=to_float(ns.peak_error_ratio),
                aborted=ns.aborted,
                observations=read_observations(ns.observations),
            )
            print(json.dumps(result, indent=2))
    except (KeyError, ValueError, OSError) as exc:
        print(f"gameday_tool: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
