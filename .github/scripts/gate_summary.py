#!/usr/bin/env python3
"""Turn a ``pgctl.report/v1`` document into a job summary and step outputs for the Resilience Gate.

Used by the composite action in ``action.yml``. It exists as a separate, tested script (rather than
inline YAML shell) for one security reason: the report is derived from the repository being scanned,
so every string in it is untrusted. Two sinks need care:

* ``$GITHUB_STEP_SUMMARY`` is rendered as Markdown/HTML, so text is escaped and length-limited.
* ``$GITHUB_OUTPUT`` is parsed line by line, so only whitelisted keys with values that match a
  strict pattern are written (a newline in a value would otherwise let the report inject outputs).

Usage:
    gate_summary.py --report report.json --exit-code N [--fail-under N] [--fail-on LEVEL]
                    [--min-coverage N] [--summary FILE] [--output FILE] [--markdown FILE]

``--summary`` / ``--output`` default to ``$GITHUB_STEP_SUMMARY`` / ``$GITHUB_OUTPUT`` and are
skipped when neither is set, so the script is also usable locally. Exit status is 0 unless
arguments are invalid: the *gate* verdict is the assessment's own exit code, applied by the caller.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

MAX_REPORT_BYTES = 20 * 1024 * 1024
MAX_FINDINGS_SHOWN = 10
SEVERITY_WEIGHT = {"critical": 8, "high": 5, "medium": 3, "low": 1}
PILLARS = ("operational_excellence", "reliability", "security", "performance", "cost")
_SAFE_OUTPUT = re.compile(r"^[0-9A-Za-z./%-]{0,16}$")
_HTML_SPECIALS = str.maketrans({"<": "&lt;", ">": "&gt;", "&": "&amp;", "|": "\\|", "`": "'"})
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")


class ReportError(ValueError):
    """The report is missing, too large, not JSON, or not the expected document."""


def load_report(path: Path) -> dict[str, Any]:
    """Read and minimally validate a report. Size is checked before parsing."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ReportError(f"report not found: {path}") from exc
    if size > MAX_REPORT_BYTES:
        raise ReportError(f"report is {size} bytes, over the {MAX_REPORT_BYTES} byte limit")
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReportError(f"report is not readable JSON: {exc}") from exc
    if not isinstance(report, dict) or report.get("schema") != "pgctl.report/v1":
        raise ReportError("report is not a pgctl.report/v1 document")
    return report


def clean(value: object, limit: int = 120) -> str:
    """Make untrusted text safe for a Markdown table cell: one line, escaped, bounded."""
    text = _CONTROL_CHARS.sub(" ", str(value)).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "..."
    return text.translate(_HTML_SPECIALS)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _fmt_number(value: Any) -> str:
    number = _number(value)
    if number is None:
        return "n/a"
    return f"{number:.1f}".removesuffix(".0")


def _fmt_percent(value: Any) -> str:
    """Coverage may be reported as a 0..1 ratio or as a 0..100 percentage; show a percentage."""
    number = _number(value)
    if number is None:
        return "n/a"
    return _fmt_number(number * 100 if 0 <= number <= 1 else number) + "%"


def extract_outputs(report: dict[str, Any] | None) -> dict[str, str]:
    """The three values exposed as action outputs, each constrained to a safe pattern."""
    summary = (report or {}).get("summary")
    summary = summary if isinstance(summary, dict) else {}
    grade = summary.get("grade")
    raw = {
        "score": ""
        if _number(summary.get("overall_score")) is None
        else _fmt_number(summary.get("overall_score")),
        "grade": grade if isinstance(grade, str) else "",
        "coverage": ""
        if _number(summary.get("coverage")) is None
        else _fmt_percent(summary.get("coverage")),
    }
    return {key: value if _SAFE_OUTPUT.match(value) else "" for key, value in raw.items()}


def _top_failures(report: dict[str, Any]) -> list[dict[str, Any]]:
    findings = report.get("findings")
    failed = (
        [f for f in findings if isinstance(f, dict) and f.get("status") == "fail"]
        if isinstance(findings, list)
        else []
    )
    failed.sort(
        key=lambda f: (-SEVERITY_WEIGHT.get(str(f.get("severity")), 0), str(f.get("rule_id")))
    )
    return failed


def render_markdown(report: dict[str, Any] | None, gate: dict[str, str], problem: str = "") -> str:
    """Markdown job summary; ``report`` is None when none exists (``problem`` says why)."""
    code = gate.get("exit_code", "")
    verdict = {"0": "PASS", "1": "FAIL (gate)"}.get(code, f"ERROR (exit {clean(code, 8)})")
    lines = [f"## Resilience Gate: {verdict}", ""]
    if report is None:
        lines += [f"No usable report was produced: {clean(problem, 200)}", ""]
        return "\n".join(lines) + "\n"

    summary = report.get("summary") if isinstance(report.get("summary"), dict) else {}
    counts = summary.get("counts") if isinstance(summary.get("counts"), dict) else {}
    service = report.get("service") if isinstance(report.get("service"), dict) else {}
    thresholds = ", ".join(
        f"{label} {clean(gate[key], 16)}"
        for key, label in (
            ("fail_under", "fail-under"),
            ("fail_on", "fail-on"),
            ("min_coverage", "min-coverage"),
        )
        if gate.get(key)
    )
    lines += [
        "| Metric | Value |",
        "| --- | --- |",
        f"| Service | {clean(service.get('name', 'unknown'), 60)} |",
        f"| Overall score | {_fmt_number(summary.get('overall_score'))} |",
        f"| Grade | {clean(summary.get('grade', 'n/a'), 8)} |",
        f"| Coverage | {_fmt_percent(summary.get('coverage'))} |",
        f"| Pass / fail / open questions | {clean(counts.get('pass', 0), 8)} "
        f"/ {clean(counts.get('fail', 0), 8)} / {clean(counts.get('open_question', 0), 8)} |",
        f"| Thresholds | {thresholds or 'none set'} |",
        "",
    ]

    pillars = report.get("pillars") if isinstance(report.get("pillars"), dict) else {}
    rows = [(name, pillars[name]) for name in PILLARS if isinstance(pillars.get(name), dict)]
    if rows:
        lines += [
            "### Pillars",
            "",
            "| Pillar | Score | Coverage | Pass | Fail | Open |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for name, pillar in rows:
            lines.append(
                f"| {clean(name.replace('_', ' '), 30)} | {_fmt_number(pillar.get('score'))} "
                f"| {_fmt_percent(pillar.get('coverage'))} "
                f"| {clean(pillar.get('pass', 0), 8)} | {clean(pillar.get('fail', 0), 8)} "
                f"| {clean(pillar.get('open_question', 0), 8)} |"
            )
        lines.append("")

    failures = _top_failures(report)
    if failures:
        lines += [
            "### Failing findings",
            "",
            "| Severity | Rule | Resource | Title |",
            "| --- | --- | --- | --- |",
        ]
        for finding in failures[:MAX_FINDINGS_SHOWN]:
            lines.append(
                f"| {clean(finding.get('severity', ''), 10)} "
                f"| {clean(finding.get('rule_id', ''), 24)} "
                f"| {clean(finding.get('resource', ''), 60)} "
                f"| {clean(finding.get('title', ''), 100)} |"
            )
        hidden = len(failures) - MAX_FINDINGS_SHOWN
        if hidden > 0:
            lines += ["", f"...and {hidden} more; see report.json in the uploaded artifact."]
        lines.append("")
    return "\n".join(lines) + "\n"


def _append(path: str | None, text: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; see the module docstring."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--exit-code", required=True)
    parser.add_argument("--fail-under", default="")
    parser.add_argument("--fail-on", default="")
    parser.add_argument("--min-coverage", default="")
    parser.add_argument("--summary", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    parser.add_argument("--output", default=os.environ.get("GITHUB_OUTPUT"))
    parser.add_argument(
        "--markdown", type=Path, help="also write the summary to this file (PR comment body)"
    )
    args = parser.parse_args(argv)

    problem = ""
    try:
        report: dict[str, Any] | None = load_report(args.report)
    except ReportError as exc:
        report, problem = None, str(exc)

    gate = {
        "exit_code": args.exit_code,
        "fail_under": args.fail_under,
        "fail_on": args.fail_on,
        "min_coverage": args.min_coverage,
    }
    markdown = render_markdown(report, gate, problem)
    _append(args.summary, markdown)
    if args.markdown:
        args.markdown.write_text(markdown, encoding="utf-8")
    outputs = extract_outputs(report)
    _append(args.output, "".join(f"{key}={value}\n" for key, value in outputs.items()))
    if args.summary is None and args.markdown is None:
        sys.stdout.write(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
