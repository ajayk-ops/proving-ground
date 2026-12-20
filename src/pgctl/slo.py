"""SLO math: error budgets, burn rates, multiwindow alert rules and a deterministic simulator.

Everything here is plain arithmetic on documented formulas (see ``docs/slo-math.md``); no
network, no LLM.  The alerting policy follows the Google SRE Workbook, chapter 5
("Alerting on SLOs"), section "Multiwindow, Multi-Burn-Rate Alerts".

Thresholds are computed with :class:`decimal.Decimal` so ``14.4 * 0.001`` is exactly ``0.0144``
and an observed ratio sitting on a threshold compares the same way on every machine; with binary
floats "does 0.0144 exceed 14.4x of a 99.9% objective?" would depend on rounding noise.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import textwrap
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

# SRE Workbook ch.5, table 5-8 gives the 14.4x/1h, 6x/6h and 1x/3d rows; the 3x/1d row is the
# ticket-severity rule in the chapter's Prometheus example.  ``budget_consumed_pct`` is the share
# of a 30-day budget each row spends (burn * long_window / period); it is re-derived from first
# principles by ``budget_consumed_pct()`` and pinned by a test, so the two cannot drift apart.
BURN_POLICY: list[dict[str, Any]] = [
    {"severity": "page", "burn": 14.4, "long": "1h", "short": "5m", "budget_consumed_pct": 2},
    {"severity": "page", "burn": 6, "long": "6h", "short": "30m", "budget_consumed_pct": 5},
    {"severity": "ticket", "burn": 3, "long": "1d", "short": "2h", "budget_consumed_pct": 10},
    {"severity": "ticket", "burn": 1, "long": "3d", "short": "6h", "budget_consumed_pct": 10},
]

RECORDING_RULE_PREFIX = "slo:sli_error:ratio_rate"
DEFAULT_WINDOW_DAYS = 30
MINUTES_PER_DAY = 1440
DAYS_PER_YEAR = 365  # Calendar convention for the "nines" table; leap years are ignored.

# Untrusted service.yaml input is bounded before it is parsed.
MAX_INPUT_BYTES = 1_048_576
MAX_YAML_DEPTH = 32
MAX_EXPR_CHARS = 4096

_UNIT_MINUTES = {"m": 1, "h": 60, "d": MINUTES_PER_DAY, "w": 7 * MINUTES_PER_DAY}
_DURATION_RE = re.compile(r"^([1-9][0-9]*)([mhdw])$")
# Names end up inside PromQL label matchers and rule-group names, so they are an allow-list rather
# than an escaping problem: no quotes, braces or whitespace can get through.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
_OPENERS = {"(": ")", "[": "]", "{": "}"}

NINES: list[dict[str, Any]] = [
    {
        "availability_pct": 99.0,
        "implication": (
            "Manual recovery and business-hours support are enough. One bad deploy can spend the "
            "whole month's budget."
        ),
    },
    {
        "availability_pct": 99.5,
        "implication": (
            "Still tolerates manual failover and slow rollbacks, but needs real alerting; "
            "customers notice outages before you do unless you measure."
        ),
    },
    {
        "availability_pct": 99.9,
        "implication": (
            "A single incident of about 43 minutes exhausts the month. Needs burn-rate alerting, "
            "an on-call rotation and rollbacks measured in minutes. A common default for "
            "user-facing APIs."
        ),
    },
    {
        "availability_pct": 99.95,
        "implication": (
            "No single point of failure: redundancy across failure domains (for example zones), "
            "automated failover and a release policy gated on remaining error budget."
        ),
    },
    {
        "availability_pct": 99.99,
        "implication": (
            "About four minutes a month: a human cannot detect, diagnose and fix in time. Needs "
            "automated remediation, progressive delivery with automatic rollback and hard "
            "dependencies at least this reliable."
        ),
    },
    {
        "availability_pct": 99.999,
        "implication": (
            "Under half a minute a month: failover must be automatic and tested continuously. "
            "Serial dependencies multiply, so every hard dependency needs redundancy; the cost "
            "curve is steep and rarely justified."
        ),
    },
]


# --------------------------------------------------------------------------------------
# Validation and unit helpers
# --------------------------------------------------------------------------------------


def _decimal(value: Any, name: str) -> Decimal:
    """Convert a real number to Decimal via ``str`` (so 99.9 stays 99.9), rejecting junk."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return Decimal(str(value))


def _objective(objective_pct: Any) -> Decimal:
    objective = _decimal(objective_pct, "objective")
    if not Decimal(0) < objective < Decimal(100):
        raise ValueError(
            f"objective must be strictly between 0 and 100 (percent), got {objective_pct!r}"
        )
    return objective


def _ratio(value: Any, name: str) -> Decimal:
    ratio = _decimal(value, name)
    if not Decimal(0) <= ratio <= Decimal(1):
        raise ValueError(f"{name} must be a ratio between 0 and 1, got {value!r}")
    return ratio


def _budget_ratio(objective_pct: Any) -> Decimal:
    """Fraction of events allowed to fail: ``(100 - objective) / 100``."""
    return (Decimal(100) - _objective(objective_pct)) / Decimal(100)


def _window_days(window_days: Any) -> int:
    if isinstance(window_days, bool) or not isinstance(window_days, int) or window_days < 1:
        raise ValueError(f"window_days must be a positive integer, got {window_days!r}")
    return window_days


def parse_duration_minutes(text: str) -> int:
    """Parse ``5m``/``1h``/``3d``/``2w`` into minutes; anything else is a ``ValueError``."""
    match = _DURATION_RE.match(text) if isinstance(text, str) else None
    if match is None:
        raise ValueError(f"invalid duration {text!r}: expected <n><unit> with unit in m, h, d, w")
    return int(match.group(1)) * _UNIT_MINUTES[match.group(2)]


def parse_window_days(text: str) -> int:
    """Parse an SLO period such as ``30d`` or ``4w`` into whole days."""
    minutes = parse_duration_minutes(text)
    if minutes % MINUTES_PER_DAY:
        raise ValueError(f"SLO window {text!r} must be a whole number of days")
    return minutes // MINUTES_PER_DAY


def known_windows() -> list[str]:
    """Every alert window used by ``BURN_POLICY``, shortest first."""
    names = {row[key] for row in BURN_POLICY for key in ("long", "short")}
    return sorted(names, key=parse_duration_minutes)


def format_duration(minutes: Any) -> str:
    """Render minutes as ``1d 2h 3m 4s`` (zero units omitted, sub-second shown as ``<1s``)."""
    total = Decimal(str(minutes)) * 60
    if total < 1:
        return "0s" if total == 0 else "<1s"
    seconds = int(total.to_integral_value())
    parts = []
    for label, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        count, seconds = divmod(seconds, size)
        if count:
            parts.append(f"{count}{label}")
    return " ".join(parts)


def _fmt(value: Decimal) -> str:
    """Plain (non-exponent) decimal text with no trailing zeros."""
    return format(value.normalize(), "f")


# --------------------------------------------------------------------------------------
# Core formulas
# --------------------------------------------------------------------------------------


def error_budget(objective_pct: float, window_days: int = DEFAULT_WINDOW_DAYS) -> dict[str, Any]:
    """Error budget for an availability-style SLO.

    ``budget_ratio`` is the fraction of events allowed to fail; ``budget_minutes`` is the same
    budget expressed as full-outage minutes over the window (valid when traffic is uniform).
    """
    ratio = _budget_ratio(objective_pct)
    minutes = ratio * _window_days(window_days) * MINUTES_PER_DAY
    return {
        "budget_ratio": float(ratio),
        "budget_minutes": float(minutes),
        "allowed_downtime_per_window": format_duration(minutes),
    }


def burn_rate(error_ratio: float, objective_pct: float) -> float:
    """How many times faster than "exactly on budget" errors are being spent.

    A burn rate of 1 exhausts the budget exactly at the end of the SLO period.
    """
    return float(_ratio(error_ratio, "error_ratio") / _budget_ratio(objective_pct))


def error_ratio_threshold(burn: float, objective_pct: float) -> float:
    """Error ratio that corresponds to a given burn rate: ``burn * (1 - objective)``."""
    return float(_burn_threshold(burn, objective_pct))


def _burn_threshold(burn: Any, objective_pct: Any) -> Decimal:
    return _decimal(burn, "burn") * _budget_ratio(objective_pct)


def _exceeds(error_ratio: Any, burn: Any, objective_pct: Any) -> bool:
    """Strictly greater than ``burn * (1 - objective)``, compared exactly in Decimal."""
    return _ratio(error_ratio, "error_ratio") > _burn_threshold(burn, objective_pct)


def budget_consumed_pct(
    burn: float, long_window: str, window_days: int = DEFAULT_WINDOW_DAYS
) -> float:
    """Percent of the period's budget spent by burning at ``burn`` for ``long_window``.

    ``consumed = burn * long_window / period``: the identity every row of ``BURN_POLICY`` is
    derived from.
    """
    period = _window_days(window_days) * MINUTES_PER_DAY
    spent = _decimal(burn, "burn") * parse_duration_minutes(long_window) / period
    return float(spent * 100)


def time_to_exhaustion_minutes(burn: float, window_days: int = DEFAULT_WINDOW_DAYS) -> float:
    """Minutes until a full budget is gone if ``burn`` is sustained from a clean slate."""
    rate = _decimal(burn, "burn")
    if rate <= 0:
        raise ValueError("burn must be positive to exhaust a budget")
    return float(_window_days(window_days) * MINUTES_PER_DAY / rate)


def downtime_minutes(availability_pct: float, days: float) -> float:
    """Full-outage minutes a given availability allows over ``days`` days."""
    return float(_budget_ratio(availability_pct) * Decimal(str(days)) * MINUTES_PER_DAY)


def nines_table() -> list[dict[str, Any]]:
    """The "cost of nines" table: allowed downtime per 30 days and per year, with implications."""
    return [
        {
            "availability_pct": row["availability_pct"],
            "downtime_per_30d": format_duration(downtime_minutes(row["availability_pct"], 30)),
            "downtime_per_year": format_duration(
                downtime_minutes(row["availability_pct"], DAYS_PER_YEAR)
            ),
            "implication": row["implication"],
        }
        for row in NINES
    ]


# --------------------------------------------------------------------------------------
# Alert evaluation and simulation
# --------------------------------------------------------------------------------------


def evaluate_alerts(slo: dict[str, Any], error_ratios: dict[str, float]) -> list[dict[str, Any]]:
    """Which ``BURN_POLICY`` alerts fire for the observed error ratio per window.

    An alert fires only if BOTH its long and short window strictly exceed
    ``burn * (1 - objective)``, mirroring the generated Prometheus expression.  A window with no
    observation never fires its alert, the same as an absent series in Prometheus.
    """
    objective = slo.get("objective") if isinstance(slo, dict) else None
    if objective is None:
        raise ValueError("slo must be a dict with an 'objective' (percent)")
    _objective(objective)
    windows = known_windows()
    unknown = sorted(set(error_ratios) - set(windows))
    if unknown:
        raise ValueError(f"unknown window(s) {unknown}; known windows: {windows}")
    observed = {
        name: _ratio(value, f"error_ratios[{name!r}]") for name, value in error_ratios.items()
    }
    period_days = parse_window_days(slo.get("window", f"{DEFAULT_WINDOW_DAYS}d"))

    firing = []
    for row in BURN_POLICY:
        threshold = _burn_threshold(row["burn"], objective)
        long_ratio, short_ratio = observed.get(row["long"]), observed.get(row["short"])
        if long_ratio is None or short_ratio is None:
            continue
        if long_ratio > threshold and short_ratio > threshold:
            firing.append(
                {
                    "severity": row["severity"],
                    "burn": row["burn"],
                    "long": row["long"],
                    "short": row["short"],
                    "threshold": float(threshold),
                    "long_error_ratio": float(long_ratio),
                    "short_error_ratio": float(short_ratio),
                    "budget_consumed_pct": budget_consumed_pct(
                        row["burn"], row["long"], period_days
                    ),
                }
            )
    return firing


def first_fire_minutes(
    objective_pct: float, error_ratio: float, row: dict[str, Any]
) -> float | None:
    """Minutes after a constant outage starts at which ``row`` would first fire (None = never).

    Model: traffic is uniform and the error ratio jumps from 0 to ``error_ratio`` at t=0 and stays
    there.  A window's average then grows linearly, ``e * min(t, w) / w``, so it crosses the
    threshold ``T`` at ``t = T * w / e`` provided ``e > T``.  Both windows must cross, and the long
    window is the later one, so the answer is ``T * long / e``.  This is the instant the average
    reaches the threshold; Prometheus will notice at its next evaluation tick after that.
    """
    threshold = _burn_threshold(row["burn"], objective_pct)
    observed = _ratio(error_ratio, "error_ratio")
    if observed <= threshold:
        return None
    return float(threshold * parse_duration_minutes(row["long"]) / observed)


def simulate(
    objective_pct: float,
    error_ratio: float,
    duration_minutes: int,
    window_days: int = DEFAULT_WINDOW_DAYS,
) -> dict[str, Any]:
    """Deterministic outcome of a constant error ratio held for ``duration_minutes``."""
    if (
        isinstance(duration_minutes, bool)
        or not isinstance(duration_minutes, int)
        or duration_minutes < 1
    ):
        raise ValueError(f"duration_minutes must be a positive integer, got {duration_minutes!r}")
    rate = Decimal(str(burn_rate(error_ratio, objective_pct)))
    period = _window_days(window_days) * MINUTES_PER_DAY
    alerts = []
    for row in BURN_POLICY:
        fires_at = first_fire_minutes(objective_pct, error_ratio, row)
        if fires_at is not None:
            alerts.append(
                {
                    "severity": row["severity"],
                    "burn": row["burn"],
                    "long": row["long"],
                    "short": row["short"],
                    "first_fire_minutes": fires_at,
                    "fires_within_duration": fires_at <= duration_minutes,
                }
            )
    alerts.sort(key=lambda alert: alert["first_fire_minutes"])
    return {
        "objective_pct": objective_pct,
        "error_ratio": error_ratio,
        "duration_minutes": duration_minutes,
        "window_days": window_days,
        "burn_rate": float(rate),
        "budget_consumed_pct": float(rate * duration_minutes / period * 100),
        "alerts": alerts,
    }


# --------------------------------------------------------------------------------------
# Prometheus rule generation
# --------------------------------------------------------------------------------------


def is_balanced(expr: str) -> bool:
    """True if ``()``, ``[]`` and ``{}`` nest properly, ignoring quoted strings."""
    stack: list[str] = []
    quote: str | None = None
    escaped = False
    for char in expr:
        if quote:
            if escaped:
                escaped = False
            elif char == "\\" and quote != "`":
                escaped = True
            elif char == quote:
                quote = None
        elif char in "\"'`":
            quote = char
        elif char in _OPENERS:
            stack.append(_OPENERS[char])
        elif char in _OPENERS.values() and (not stack or stack.pop() != char):
            return False
    return not stack and quote is None


def _name(value: Any, field: str) -> str:
    if not isinstance(value, str) or _NAME_RE.match(value) is None:
        raise ValueError(f"{field} must match {_NAME_RE.pattern}, got {value!r}")
    return value


def _sli_template(slo: dict[str, Any], label: str) -> str:
    sli = slo.get("sli")
    template = sli.get("errorRatio") if isinstance(sli, dict) else None
    if not isinstance(template, str) or not template.strip():
        raise ValueError(f"{label}: sli.errorRatio must be a non-empty PromQL template string")
    if len(template) > MAX_EXPR_CHARS:
        raise ValueError(f"{label}: sli.errorRatio exceeds {MAX_EXPR_CHARS} characters")
    if "{window}" not in template:
        # Without the placeholder every window would record the same expression and the
        # multiwindow logic would silently degenerate into a single window.
        raise ValueError(f"{label}: sli.errorRatio must contain the {{window}} placeholder")
    if not is_balanced(template.replace("{window}", "5m")):
        raise ValueError(f"{label}: sli.errorRatio has unbalanced brackets or quotes")
    return template


def _runbook_url(slo: dict[str, Any], base_url: str | None) -> str | None:
    runbook = slo.get("runbook")
    if runbook is None:
        return None
    if not isinstance(runbook, str) or not runbook.strip() or len(runbook) > 512:
        raise ValueError(
            f"runbook must be a non-empty string up to 512 characters, got {runbook!r}"
        )
    return f"{base_url.rstrip('/')}/{runbook.lstrip('/')}" if base_url else runbook


def _selector(window: str, service: str, slo_name: str) -> str:
    return f'{RECORDING_RULE_PREFIX}{window}{{service="{service}",slo="{slo_name}"}}'


def _alert_rule(
    row: dict[str, Any],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    service, slo_name, objective = ctx["service"], ctx["slo"], ctx["objective"]
    budget = _budget_ratio(objective)
    factor = _fmt(_decimal(row["burn"], "burn"))
    limit = f"> ({factor} * {_fmt(budget)})"
    threshold_pct = _fmt(_burn_threshold(row["burn"], objective) * 100)
    consumed = _fmt(
        Decimal(str(round(budget_consumed_pct(row["burn"], row["long"], ctx["days"]), 2)))
    )
    labels = {
        "severity": row["severity"],
        "service": service,
        "slo": slo_name,
        "burn_rate": factor,
        "long_window": row["long"],
        "short_window": row["short"],
    }
    if ctx["owner"]:
        labels["owner"] = ctx["owner"]
    annotations = {
        "summary": f"{service} {slo_name} SLO is burning error budget at {factor}x or faster",
        "description": (
            f"The error ratio exceeded {threshold_pct}% over both {row['long']} and "
            f"{row['short']} (objective {_fmt(Decimal(str(objective)))}% over {ctx['days']}d). "
            f"Sustained for {row['long']}, this spends {consumed}% of the error budget."
        ),
    }
    if ctx["runbook_url"]:
        annotations["runbook_url"] = ctx["runbook_url"]
    return {
        "alert": f"SLOBurnRate{row['long']}",
        "expr": (
            f"{_selector(row['long'], service, slo_name)} {limit}\n"
            f"and\n"
            f"{_selector(row['short'], service, slo_name)} {limit}"
        ),
        "labels": labels,
        "annotations": annotations,
    }


def _slo_group(service: str, owner: str | None, slo: Any, base_url: str | None) -> dict[str, Any]:
    if not isinstance(slo, dict):
        raise ValueError(f"each entry in spec.slos must be a mapping, got {slo!r}")
    slo_name = _name(slo.get("name"), "slo name")
    label = f"slo {slo_name!r}"
    objective = slo.get("objective")
    _objective(objective)
    days = parse_window_days(slo.get("window", f"{DEFAULT_WINDOW_DAYS}d"))
    longest = max(parse_duration_minutes(row["long"]) for row in BURN_POLICY)
    if days * MINUTES_PER_DAY < longest:
        raise ValueError(
            f"{label}: window {days}d is shorter than the longest alert window "
            f"({longest // MINUTES_PER_DAY}d); use a window of at least that length"
        )
    template = _sli_template(slo, label)
    ctx = {
        "service": service,
        "slo": slo_name,
        "objective": objective,
        "days": days,
        "owner": owner,
        "runbook_url": _runbook_url(slo, base_url),
    }
    recording = [
        {
            "record": f"{RECORDING_RULE_PREFIX}{window}",
            "expr": template.replace("{window}", window),
            "labels": {"service": service, "slo": slo_name},
        }
        for window in known_windows()
    ]
    # One group per SLO: rules in a group run in order, so alerts always read the recording
    # rules evaluated in the same cycle instead of a stale previous-cycle sample.
    return {
        "name": f"slo-{service}-{slo_name}",
        "interval": "1m",
        "rules": recording + [_alert_rule(row, ctx) for row in BURN_POLICY],
    }


def generate_rules(service: dict[str, Any], runbook_base_url: str | None = None) -> dict[str, Any]:
    """Prometheus rule-file dict for every SLO in a ``service.yaml`` mapping.

    Per SLO: one recording rule per alert window (``slo:sli_error:ratio_rate<window>``) built by
    substituting ``{window}`` in ``sli.errorRatio``, then one alert per ``BURN_POLICY`` row whose
    expression requires both windows to exceed ``burn * (1 - objective/100)``.
    """
    if not isinstance(service, dict):
        raise ValueError("service must be a mapping parsed from service.yaml")
    metadata = service.get("metadata")
    spec = service.get("spec")
    if not isinstance(metadata, dict) or not isinstance(spec, dict):
        raise ValueError("service.yaml needs 'metadata' and 'spec' mappings")
    name = _name(metadata.get("name"), "metadata.name")
    owner = metadata.get("owner")
    owner = _name(owner, "metadata.owner") if owner is not None else None
    slos = spec.get("slos")
    if not isinstance(slos, list) or not slos:
        raise ValueError("spec.slos must be a non-empty list")
    if runbook_base_url is not None and not re.match(r"^https?://\S+$", runbook_base_url):
        raise ValueError(
            f"runbook base URL must be http(s) with no whitespace, got {runbook_base_url!r}"
        )
    groups = [_slo_group(name, owner, slo, runbook_base_url) for slo in slos]
    names = [group["name"] for group in groups]
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate SLO names in spec.slos: {sorted(names)}")
    return {"groups": groups}


class _RuleDumper(yaml.SafeDumper):
    """SafeDumper that writes multi-line PromQL as readable ``|`` blocks."""


def _present_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_RuleDumper.add_representer(str, _present_str)


def dump_rules(rules: dict[str, Any]) -> str:
    """Serialise a rule-file dict with stable key order (insertion order, never sorted)."""
    return yaml.dump(
        rules, Dumper=_RuleDumper, sort_keys=False, default_flow_style=False, width=10_000
    )


# --------------------------------------------------------------------------------------
# Untrusted file loading
# --------------------------------------------------------------------------------------


def load_service_file(path: str | Path) -> dict[str, Any]:
    """Load a ``service.yaml`` defensively: size cap, no YAML aliases, bounded nesting."""
    target = Path(path)
    if target.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError(f"{target} is larger than {MAX_INPUT_BYTES} bytes")
    text = target.read_text(encoding="utf-8")
    depth = 0
    for event in yaml.parse(text, Loader=yaml.SafeLoader):
        if isinstance(event, yaml.AliasEvent):
            # Aliases are how "billion laughs" documents expand a few KB into gigabytes.
            raise ValueError(f"{target}: YAML aliases are not allowed")
        if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
            depth += 1
            if depth > MAX_YAML_DEPTH:
                raise ValueError(f"{target}: YAML nesting deeper than {MAX_YAML_DEPTH}")
        elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
            depth -= 1
    loaded = yaml.safe_load(text)
    if not isinstance(loaded, dict):
        raise ValueError(f"{target}: expected a YAML mapping at the top level")
    return loaded


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2))


def _percent(ratio: float) -> str:
    return f"{_fmt(Decimal(str(ratio)) * 100)}%"


def _cmd_budget(args: argparse.Namespace) -> int:
    days = parse_window_days(args.window)
    budget = error_budget(args.objective, days)
    if args.format == "json":
        _print_json({"objective_pct": args.objective, "window_days": days, **budget})
        return 0
    print(f"Objective:         {args.objective}% over {days}d")
    print(f"Error budget:      {_percent(budget['budget_ratio'])} of events")
    print(f"Allowed downtime:  {budget['allowed_downtime_per_window']}")
    print(f"                   ({budget['budget_minutes']:g} minutes of full outage)")
    return 0


def _cmd_burn(args: argparse.Namespace) -> int:
    rate = burn_rate(args.error_ratio, args.objective)
    days = parse_window_days(args.window)
    exhaust = time_to_exhaustion_minutes(rate, days) if rate > 0 else None
    rows = [
        {
            **{key: row[key] for key in ("severity", "burn", "long", "short")},
            "threshold": error_ratio_threshold(row["burn"], args.objective),
            "exceeded": _exceeds(args.error_ratio, row["burn"], args.objective),
        }
        for row in BURN_POLICY
    ]
    if args.format == "json":
        _print_json(
            {
                "burn_rate": rate,
                "window_days": days,
                "time_to_exhaustion_minutes": exhaust,
                "policy": rows,
            }
        )
        return 0
    print(f"Error ratio:  {_percent(args.error_ratio)}  (objective {args.objective}%)")
    print(f"Burn rate:    {rate:g}x")
    print(
        f"Budget gone:  {format_duration(exhaust) if exhaust else 'never'} if sustained "
        f"({days}d window)"
    )
    print("\nPolicy rows (an alert also needs the short window to agree):")
    for row in rows:
        verdict = "above" if row["exceeded"] else "below"
        print(
            f"  {row['severity']:<6} {row['burn']:>5g}x over {row['long']:>2}/{row['short']:<3}"
            f" threshold {_percent(row['threshold']):>8}  now {verdict}"
        )
    return 0


def _cmd_gen(args: argparse.Namespace) -> int:
    rules = generate_rules(load_service_file(args.service), args.runbook_base_url)
    text = dump_rules(rules)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}: {len(rules['groups'])} group(s)", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


def _cmd_simulate(args: argparse.Namespace) -> int:
    result = simulate(
        args.objective,
        args.error_ratio,
        parse_duration_minutes(args.duration),
        parse_window_days(args.window),
    )
    if args.format == "json":
        _print_json(result)
        return 0
    print(
        f"Objective {args.objective}% over {result['window_days']}d, error ratio "
        f"{_percent(args.error_ratio)} held for {args.duration} from a clean start"
    )
    print(f"Burn rate:             {result['burn_rate']:g}x")
    print(
        f"Budget consumed:       {result['budget_consumed_pct']:.3g}% of the "
        f"{result['window_days']}d budget"
    )
    fired = [a for a in result["alerts"] if a["fires_within_duration"]]
    pending = [a for a in result["alerts"] if not a["fires_within_duration"]]
    if not result["alerts"]:
        print("Alerts:                none would fire at this error ratio, however long it lasts")
    for title, group in (
        (f"Fire within the {args.duration}:", fired),
        ("Would fire if the outage continued:", pending),
    ):
        if group:
            print(title)
        for alert in group:
            print(
                f"  {alert['severity']:<6} {alert['burn']:g}x over {alert['long']}/{alert['short']}"
                f"  first fires at +{format_duration(alert['first_fire_minutes'])}"
            )
    return 0


def _cmd_nines(args: argparse.Namespace) -> int:
    table = nines_table()
    if args.format == "json":
        _print_json(table)
        return 0
    head = f"{'Availability':<13}{'Per 30d':<12}{'Per year (365d)':<17}"
    print(f"{head}Operational implication")
    for row in table:
        cells = (
            f"{row['availability_pct']:<13g}{row['downtime_per_30d']:<12}"
            f"{row['downtime_per_year']:<17}"
        )
        print(
            textwrap.fill(
                row["implication"],
                width=100,
                initial_indent=cells,
                subsequent_indent=" " * len(cells),
            )
        )
    return 0


def _guard(handler: Any) -> Any:
    """Turn input errors into exit code 2 with a one-line message instead of a traceback."""

    def wrapped(args: argparse.Namespace) -> int:
        try:
            return handler(args)
        except (ValueError, OSError, yaml.YAMLError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    return wrapped


def register(subparsers: Any) -> None:
    """Add the ``slo`` command group (budget, burn, gen, simulate, nines)."""
    slo = subparsers.add_parser("slo", help="error budgets, burn-rate alert rules, simulation")
    commands = slo.add_subparsers(dest="slo_command", required=True, metavar="COMMAND")

    def add(name: str, handler: Any, help_text: str, fmt: bool = True) -> argparse.ArgumentParser:
        parser = commands.add_parser(name, help=help_text, description=help_text)
        parser.set_defaults(func=_guard(handler))
        if fmt:
            parser.add_argument("--format", choices=("text", "json"), default="text")
        return parser

    budget = add("budget", _cmd_budget, "error budget for an objective and window")
    budget.add_argument("--objective", type=float, required=True, help="percent, e.g. 99.9")
    budget.add_argument(
        "--window", default=f"{DEFAULT_WINDOW_DAYS}d", help="SLO period (default 30d)"
    )

    burn = add("burn", _cmd_burn, "burn rate for an observed error ratio")
    burn.add_argument("--error-ratio", type=float, required=True, help="fraction, e.g. 0.01")
    burn.add_argument("--objective", type=float, required=True, help="percent, e.g. 99.9")
    burn.add_argument(
        "--window", default=f"{DEFAULT_WINDOW_DAYS}d", help="SLO period (default 30d)"
    )

    gen = add("gen", _cmd_gen, "generate a Prometheus rule file from service.yaml", fmt=False)
    gen.add_argument("service", help="path to service.yaml")
    gen.add_argument("--out", help="write rules here instead of stdout")
    gen.add_argument("--runbook-base-url", help="prefix joined to each SLO's relative runbook path")

    sim = add("simulate", _cmd_simulate, "simulate a constant outage against the alert policy")
    sim.add_argument("--objective", type=float, required=True, help="percent, e.g. 99.9")
    sim.add_argument("--error-ratio", type=float, required=True, help="fraction, e.g. 0.02")
    sim.add_argument("--duration", required=True, help="how long the outage lasts, e.g. 30m")
    sim.add_argument("--window", default=f"{DEFAULT_WINDOW_DAYS}d", help="SLO period (default 30d)")

    add("nines", _cmd_nines, "downtime allowed by each availability level, and what it implies")
