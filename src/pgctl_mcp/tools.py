"""Tool implementations: plain functions over validated inputs (no MCP SDK imports).

Every function is read-only by construction: it reads files only through ``Root`` (confined),
calls pure pgctl functions, and returns JSON-serialisable data.  No tool writes files, starts a
process or opens a socket.  pgctl modules are imported lazily so a missing or half-built module
yields a clear ``unavailable`` error for that tool instead of taking the whole server down.
"""

from __future__ import annotations

import importlib
import json
import math
import os
import re
import sys
from types import ModuleType
from typing import Any

from pgctl_mcp.confine import ConfinementError, Root

MAX_FINDINGS = 400
MAX_STRING_CHARS = 2_000
MAX_MARKDOWN_CHARS = 200_000
MAX_REPORT_CHARS = 5_000_000
MAX_DEPTH = 40
SURVIVE_LEVELS = ("node", "zone", "region")
BUDGET_PRIORITIES = ("low", "balanced", "high_resilience")
# C0/C1 controls (except tab/newline) and bidi/zero-width characters: no legitimate use in the
# evidence excerpts and a classic way to hide text from a human reviewing model output.
_UNSAFE_CHARS = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069]"
)


class ToolFailure(Exception):
    """A tool call that must be reported to the client as an error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _module(name: str) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        raise ToolFailure(
            "unavailable",
            f"{name} is not importable in this installation ({exc.name or 'unknown'})",
        ) from exc


def sanitize(value: Any, depth: int = 0) -> Any:
    """Strip unsafe characters and cap string length throughout a JSON-like structure."""
    if depth > MAX_DEPTH:
        return "<truncated: too deep>"
    if isinstance(value, str):
        cleaned = _UNSAFE_CHARS.sub("", value)
        return (
            cleaned
            if len(cleaned) <= MAX_STRING_CHARS
            else cleaned[:MAX_STRING_CHARS] + "...[truncated]"
        )
    if isinstance(value, list):
        return [sanitize(v, depth + 1) for v in value]
    if isinstance(value, dict):
        return {str(k): sanitize(v, depth + 1) for k, v in value.items()}
    return value


def _number(value: Any, name: str, low: float, high: float, *, inclusive_low: bool = True) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ToolFailure("invalid_argument", f"{name} must be a finite number")
    below = value < low if inclusive_low else value <= low
    if below or value > high:
        raise ToolFailure("invalid_argument", f"{name} must be within {low}..{high}")
    return float(value)


def _confined(call: Any, *args: Any) -> Any:
    try:
        return call(*args)
    except ConfinementError as exc:
        raise ToolFailure("path_rejected", str(exc)) from exc


def assess(root: Root, path: str, service_file: str | None = None) -> dict[str, Any]:
    """Run ``pgctl.api.assess`` on a path inside the root and return a bounded report."""
    api = _module("pgctl.api")
    models = _module("pgctl.models")
    resolved = _confined(root.resolve, path)
    check = root.resolve_dir if os.path.isdir(resolved) else root.resolve_file
    resolved = _confined(check, path)
    service = _confined(root.resolve_file, service_file) if service_file else None
    try:
        report = api.assess(resolved, service_file=service, deterministic=True)
    except models.PGError as exc:
        raise ToolFailure("assess_failed", str(exc)) from exc
    except Exception as exc:  # never leak a traceback or paths to the client
        print(f"pgctl_mcp: assess crashed: {exc!r}", file=sys.stderr)
        raise ToolFailure("internal", f"assessment failed ({type(exc).__name__})") from exc
    return _bound_report(report, root, resolved)


def _bound_report(report: dict[str, Any], root: Root, resolved: str) -> dict[str, Any]:
    out = dict(report)
    out["target"] = _relative(root, resolved)
    findings = list(out.get("findings", []))
    if len(findings) > MAX_FINDINGS:
        out["findings"] = findings[:MAX_FINDINGS]
        out["truncated"] = {"findings_total": len(findings), "findings_returned": MAX_FINDINGS}
    return sanitize(out)


def _relative(root: Root, resolved: str) -> str:
    rel = os.path.relpath(resolved, root.path)
    return "." if rel == "." else rel.replace(os.sep, "/")


def _report_arg(root: Root, value: Any, name: str) -> dict[str, Any]:
    if isinstance(value, str):
        text = _confined(root.read_text, value)
    elif isinstance(value, dict):
        text = json.dumps(value)
    else:
        raise ToolFailure(
            "invalid_argument", f"{name} must be a report object or a path to report.json"
        )
    if len(text) > MAX_REPORT_CHARS:
        raise ToolFailure(
            "invalid_argument", f"{name} is larger than {MAX_REPORT_CHARS} characters"
        )
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ToolFailure("invalid_argument", f"{name} is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ToolFailure("invalid_argument", f"{name} must be a JSON object")
    return parsed


def diff_reports(root: Root, before: Any, after: Any) -> dict[str, Any]:
    """Compare two ``pgctl.report/v1`` reports (objects, or paths to report.json in the root)."""
    api = _module("pgctl.api")
    models = _module("pgctl.models")
    old, new = _report_arg(root, before, "before"), _report_arg(root, after, "after")
    try:
        return sanitize(api.diff_reports(old, new))
    except (models.PGError, KeyError, TypeError) as exc:
        raise ToolFailure(
            "diff_failed", f"reports are not comparable ({type(exc).__name__}: {exc})"
        ) from exc


def slo_budget(objective_pct: float, window_days: int = 30) -> dict[str, Any]:
    """Error budget for an availability objective (percent) over a window (days)."""
    objective = _number(objective_pct, "objective_pct", 0, 100, inclusive_low=False)
    if objective >= 100:
        raise ToolFailure(
            "invalid_argument", "objective_pct must be below 100 (a 100% SLO has no budget)"
        )
    days = _number(window_days, "window_days", 1, 366)
    return sanitize(_module("pgctl.slo").error_budget(objective, int(days)))


def slo_generate_rules(root: Root, service_file: str) -> dict[str, Any]:
    """Generate multiwindow multi-burn-rate Prometheus rules from a confined ``service.yaml``."""
    slo = _module("pgctl.slo")
    path = _confined(root.resolve_file, service_file)
    try:
        rules = slo.generate_rules(slo.load_service_file(path))
        rendered = slo.dump_rules(rules) if hasattr(slo, "dump_rules") else None
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise ToolFailure(
            "invalid_service", f"cannot generate rules ({type(exc).__name__}: {exc})"
        ) from exc
    result: dict[str, Any] = {"rules": rules}
    if rendered is not None:
        result["yaml"] = rendered
    return sanitize(result)


def redundancy_advise(
    survive: str,
    read_during_regional_outage: bool = False,
    rpo_minutes: float | None = None,
    budget_priority: str = "balanced",
) -> dict[str, Any]:
    """Recommend an Azure Storage redundancy option from requirements (sourced catalog)."""
    if survive not in SURVIVE_LEVELS:
        raise ToolFailure("invalid_argument", f"survive must be one of {SURVIVE_LEVELS}")
    if budget_priority not in BUDGET_PRIORITIES:
        raise ToolFailure("invalid_argument", f"budget_priority must be one of {BUDGET_PRIORITIES}")
    if not isinstance(read_during_regional_outage, bool):
        raise ToolFailure("invalid_argument", "read_during_regional_outage must be a boolean")
    rpo = None if rpo_minutes is None else _number(rpo_minutes, "rpo_minutes", 0, 525_600)
    request = {
        "survive": survive,
        "read_during_regional_outage": read_during_regional_outage,
        "rpo_minutes": rpo,
        "budget_priority": budget_priority,
    }
    try:
        return sanitize(_module("pgctl.redundancy").advise(request))
    except (ValueError, KeyError) as exc:
        raise ToolFailure("advise_failed", str(exc)) from exc


def postmortem_lint(
    root: Root, markdown: str | None = None, path: str | None = None
) -> dict[str, Any]:
    """Lint a postmortem for blame language, missing sections and unowned action items."""
    if (markdown is None) == (path is None):
        raise ToolFailure("invalid_argument", "provide exactly one of markdown or path")
    text = markdown if markdown is not None else _confined(root.read_text, path)
    if not isinstance(text, str) or len(text) > MAX_MARKDOWN_CHARS:
        raise ToolFailure(
            "invalid_argument", f"postmortem must be text up to {MAX_MARKDOWN_CHARS} characters"
        )
    violations = _module("pgctl.postmortem").lint(text)
    return {"clean": not violations, "violations": sanitize(list(violations))}
