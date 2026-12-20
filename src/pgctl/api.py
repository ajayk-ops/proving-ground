"""Public Python API (also what the MCP server imports). Return values are plain,
JSON-serialisable dicts with a stable shape (schema ``pgctl.report/v1``)."""

from __future__ import annotations

from typing import Any

from pgctl import engine
from pgctl.models import SCHEMA, PGError


def assess(
    path: str,
    service_file: str | None = None,
    rules_dir: str | None = None,
    deterministic: bool = True,
) -> dict[str, Any]:
    """Assess ``path`` (directory or file). ``deterministic=True`` omits the timestamp so two
    runs over the same evidence are byte-identical."""
    return engine.run(path, service_file, rules_dir, deterministic)


def _check(report: dict[str, Any], label: str) -> None:
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        raise PGError(f"{label} is not a {SCHEMA} report")


def _statuses(report: dict[str, Any]) -> dict[str, dict[str, str]]:
    """rule id -> {resource: status}. Rules, not resources, are the unit of comparison."""
    out: dict[str, dict[str, str]] = {}
    for f in report["findings"]:
        out.setdefault(f["rule_id"], {})[f["resource"]] = f["status"]
    return out


def _delta(after: float | None, before: float | None) -> float | None:
    return None if after is None or before is None else round(after - before, 1)


def _resource_detail(
    old: dict[str, dict[str, str]], new: dict[str, dict[str, str]]
) -> dict[str, list[dict[str, Any]]]:
    """Per-resource changes behind the rule-level lists (secondary information)."""
    detail: dict[str, list[dict[str, Any]]] = {}
    for rule_id in sorted(old.keys() | new.keys()):
        before, after = old.get(rule_id, {}), new.get(rule_id, {})
        changes = [
            {"resource": res, "before": before.get(res), "after": after.get(res)}
            for res in sorted(before.keys() | after.keys())
            if before.get(res) != after.get(res)
        ]
        if changes:
            detail[rule_id] = changes
    return detail


def diff_reports(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compare two reports, rule by rule.

    Resources get renamed between revisions (a workflow called ``build`` becomes ``ci``), so
    matching on (rule, resource) would report the same unfixed rule as both gone and new.
    Each rule is therefore judged on the *set* of statuses it has across all its resources:

    * fixed          - failed somewhere before, and passes on every resource after
    * regressed      - had passes and no failures before, fails somewhere after
    * new_fail       - fails after, and was not evaluated (or only open) before
    * still_failing  - fails somewhere both before and after, even if on different resources
    * new_open       - has an open question after that it did not have before
    * resolved_open  - had an open question before and has none after (and is evaluated)
    * no_longer_evaluated - failed before and no longer produces any finding

    ``resource_detail`` keeps the per-resource changes for anyone who needs them.
    """
    _check(before, "before")
    _check(after, "after")
    old, new = _statuses(before), _statuses(after)
    fixed, regressed, new_fail = set(), set(), set()
    new_open, resolved_open, still_failing, gone = set(), set(), set(), set()
    for rule_id in old.keys() | new.keys():
        was, now = set(old.get(rule_id, {}).values()), set(new.get(rule_id, {}).values())
        if "fail" in now:
            if "fail" in was:
                still_failing.add(rule_id)
            elif "pass" in was:
                regressed.add(rule_id)
            else:
                new_fail.add(rule_id)
        elif "fail" in was:
            if now == {"pass"}:
                fixed.add(rule_id)
            elif not now:
                gone.add(rule_id)
        if "open_question" in now and "open_question" not in was:
            new_open.add(rule_id)
        if "open_question" in was and now and "open_question" not in now:
            resolved_open.add(rule_id)
    pillars = {
        p: _delta(after["pillars"][p]["score"], before["pillars"][p]["score"])
        for p in after["pillars"]
    }
    b, a = before["summary"], after["summary"]
    return {
        "before_score": b["overall_score"],
        "after_score": a["overall_score"],
        "score_delta": _delta(a["overall_score"], b["overall_score"]),
        "before_grade": b["grade"],
        "after_grade": a["grade"],
        "pillars": pillars,
        "fixed": sorted(fixed),
        "regressed": sorted(regressed),
        "new_fail": sorted(new_fail),
        "new_open": sorted(new_open),
        "resolved_open": sorted(resolved_open),
        "still_failing": sorted(still_failing),
        "no_longer_evaluated": sorted(gone),
        "resource_detail": _resource_detail(old, new),
    }
