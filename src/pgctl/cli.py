"""``pgctl`` command line.

Exit codes: 0 success, 1 a gate or lint check failed, 2 usage or input error.
Sibling command groups (``slo``, ``redundancy``, ``postmortem``) are optional modules that
attach themselves through ``register(subparsers)``; if one is not installed it is skipped.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from typing import Any

from pgctl import __version__, api
from pgctl.models import PILLARS, SCHEMA, SEVERITIES, PGError
from pgctl.report import (
    explain_text,
    render_text,
    rules_markdown,
    scorecard_html,
    write_outputs,
)
from pgctl.rules import load_rules
from pgctl.sarif import to_sarif
from pgctl.util import read_bounded

OK, GATE_FAILED, USAGE = 0, 1, 2
OPTIONAL_COMMANDS = ("slo", "redundancy", "postmortem")
# Severities a --fail-on threshold covers (it means "this severity or worse").
_FAIL_ON = {
    "critical": ("critical",),
    "high": ("critical", "high"),
    "medium": ("critical", "high", "medium"),
}


def _err(message: str) -> None:
    print(f"pgctl: error: {message}", file=sys.stderr)


def _load_json(path: str) -> dict[str, Any]:
    try:
        data = json.loads(read_bounded(path).decode("utf-8"))
    except (OSError, ValueError) as exc:  # includes JSONDecodeError and UnicodeDecodeError
        raise PGError(f"{path}: cannot read JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise PGError(f"{path}: not a {SCHEMA} report")
    return data


def _check_gates(report: dict[str, Any], args: argparse.Namespace) -> list[str]:
    """Return human-readable reasons the quality gate failed (empty list = pass)."""
    problems = []
    summary = report["summary"]
    score = summary["overall_score"]
    if args.fail_under is not None and (score is None or score < args.fail_under):
        shown = "n/a" if score is None else f"{score:g}"
        problems.append(f"overall score {shown} is below --fail-under {args.fail_under:g}")
    if args.min_coverage is not None and summary["coverage"] < args.min_coverage:
        problems.append(
            f"evidence coverage {summary['coverage']:g}% is below --min-coverage "
            f"{args.min_coverage:g}%"
        )
    if args.fail_on:
        offending = [
            f for f in report["findings"]
            if f["status"] == "fail" and f["severity"] in _FAIL_ON[args.fail_on]
        ]  # fmt: skip
        if offending:
            ids = ", ".join(sorted({f["rule_id"] for f in offending}))
            problems.append(
                f"{len(offending)} failing finding(s) at severity {args.fail_on} or worse ({ids})"
            )
    return problems


def _cmd_assess(args: argparse.Namespace) -> int:
    report = api.assess(
        args.path, service_file=args.service, rules_dir=args.rules, deterministic=args.deterministic
    )
    if args.out:
        write_outputs(report, args.out)
    if args.sarif:
        target = os.path.abspath(args.path)
        base = target if os.path.isdir(target) else os.path.dirname(target)
        prefix = os.path.relpath(base, os.getcwd())
        sarif = to_sarif(report, "" if prefix.startswith("..") else prefix.replace(os.sep, "/"))
        os.makedirs(os.path.dirname(os.path.abspath(args.sarif)), exist_ok=True)
        with open(args.sarif, "w", encoding="utf-8") as handle:
            json.dump(sarif, handle, indent=2)
            handle.write("\n")
    print(json.dumps(report, indent=2) if args.format == "json" else render_text(report))
    problems = _check_gates(report, args)
    for problem in problems:
        print(f"gate failed: {problem}", file=sys.stderr)
    return GATE_FAILED if problems else OK


_DIFF_SECTIONS = (
    "fixed",
    "regressed",
    "new_fail",
    "new_open",
    "resolved_open",
    "still_failing",
    "no_longer_evaluated",
)


def _cmd_diff(args: argparse.Namespace) -> int:
    result = api.diff_reports(_load_json(args.before), _load_json(args.after))
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        delta = result["score_delta"]
        shown = "n/a" if delta is None else f"{delta:+g}"
        print(
            f"score {result['before_score']} -> {result['after_score']} ({shown}), "
            f"grade {result['before_grade']} -> {result['after_grade']}"
        )
        for pillar, change in result["pillars"].items():
            print(f"  {pillar:<24}{'n/a' if change is None else f'{change:+g}'}")
        for key in _DIFF_SECTIONS:
            if result[key]:
                print(f"{key.replace('_', ' ')} ({len(result[key])}): {', '.join(result[key])}")
    # A rule that newly fails, got worse, or newly lost its evidence (new_open) all count: otherwise
    # deleting evidence could turn a failing rule into an unscored one and "improve" the grade.
    regressed = bool(result["regressed"] or result["new_fail"] or result["new_open"])
    return GATE_FAILED if args.fail_on_regression and regressed else OK


def _cmd_rules_list(args: argparse.Namespace) -> int:
    rules = [
        r for r in load_rules(args.rules)
        if (not args.pillar or r.pillar == args.pillar)
        and (not args.severity or r.severity == args.severity)
    ]  # fmt: skip
    if args.format == "json":
        print(json.dumps([r.to_summary() for r in rules], indent=2))
    elif args.format == "md":
        print(rules_markdown(rules), end="")
    else:
        for r in rules:
            print(f"{r.id:<13}{r.severity:<9}{r.pillar:<24}{r.title}")
        print(f"\n{len(rules)} rules")
    return OK


def _cmd_rules_explain(args: argparse.Namespace) -> int:
    for rule in load_rules(args.rules):
        if rule.id == args.rule_id.upper():
            if args.format == "json":
                print(json.dumps({**rule.to_summary(), "rationale": rule.rationale,
                                  "remediation": rule.remediation, "question": rule.question},
                                 indent=2))  # fmt: skip
            else:
                print(explain_text(rule))
            return OK
    _err(f"unknown rule {args.rule_id!r}; run `pgctl rules list`")
    return USAGE


def _cmd_report(args: argparse.Namespace) -> int:
    report = _load_json(args.report)
    if not (args.html or args.out):
        _err("nothing to do: pass --html FILE and/or --out DIR")
        return USAGE
    if args.html:
        with open(args.html, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(scorecard_html(report))
    if args.out:
        write_outputs(report, args.out)
    return OK


def _cmd_version(_: argparse.Namespace) -> int:
    print(f"pgctl {__version__}")
    return OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pgctl",
        description="Proving Ground: evidence-grounded resilience engineering. "
        "Don't claim resilience. Prove it.",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    a = sub.add_parser("assess", help="assess a directory or file of infrastructure evidence")
    a.add_argument("path", help="directory (or single file) to assess")
    a.add_argument("--service", metavar="FILE", help="service.yaml (default: discovered in PATH)")
    a.add_argument("--rules", metavar="DIR", help="extra rule YAML files to load")
    a.add_argument("--out", metavar="DIR", help="write report.json, evidence map, scorecard.html")
    a.add_argument("--format", choices=("text", "json"), default="text")
    a.add_argument("--sarif", metavar="FILE", help="also write SARIF 2.1.0 for code scanning")
    a.add_argument("--fail-under", type=float, metavar="N", help="exit 1 if score < N")
    a.add_argument(
        "--fail-on", choices=sorted(_FAIL_ON), help="exit 1 on failures at this severity+"
    )
    a.add_argument("--min-coverage", type=float, metavar="N", help="exit 1 if coverage %% < N")
    a.add_argument(
        "--deterministic", action=argparse.BooleanOptionalAction, default=True,
        help="omit the timestamp so identical evidence gives identical output (default)",
    )  # fmt: skip
    a.set_defaults(func=_cmd_assess)

    d = sub.add_parser("diff", help="compare two report.json files")
    d.add_argument("before")
    d.add_argument("after")
    d.add_argument("--format", choices=("text", "json"), default="text")
    d.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="exit 1 if a rule newly fails, regressed, or lost its evidence",
    )
    d.set_defaults(func=_cmd_diff)

    r = sub.add_parser("rules", help="inspect the rule catalogue")
    rsub = r.add_subparsers(dest="rules_command", metavar="ACTION", required=True)
    rl = rsub.add_parser("list", help="list rules")
    rl.add_argument("--format", choices=("text", "json", "md"), default="text")
    rl.add_argument("--pillar", choices=PILLARS)
    rl.add_argument("--severity", choices=SEVERITIES)
    rl.add_argument("--rules", metavar="DIR", help="include extra rule files")
    rl.set_defaults(func=_cmd_rules_list)
    rx = rsub.add_parser("explain", help="show rationale, remediation and references")
    rx.add_argument("rule_id")
    rx.add_argument("--format", choices=("text", "json"), default="text")
    rx.add_argument("--rules", metavar="DIR", help="include extra rule files")
    rx.set_defaults(func=_cmd_rules_explain)

    rp = sub.add_parser("report", help="render outputs from an existing report.json")
    rp.add_argument("report")
    rp.add_argument("--html", metavar="FILE", help="write the self-contained scorecard")
    rp.add_argument("--out", metavar="DIR", help="write all output files")
    rp.set_defaults(func=_cmd_report)

    v = sub.add_parser("version", help="print the version")
    v.set_defaults(func=_cmd_version)

    for name in OPTIONAL_COMMANDS:
        try:
            importlib.import_module(f"pgctl.{name}").register(sub)
        except ImportError as exc:
            if exc.name != f"pgctl.{name}":  # a real import error inside the module
                raise
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits with 2 on usage errors, 0 for --help
        return int(exc.code) if isinstance(exc.code, int) else USAGE
    if not getattr(args, "func", None):
        parser.print_help(sys.stderr)
        return USAGE
    try:
        return int(args.func(args))
    except PGError as exc:
        _err(str(exc))
        return USAGE
    except BrokenPipeError:
        return OK
    except OSError as exc:
        _err(f"{exc.filename or ''}: {exc.strerror or exc}".strip(": "))
        return USAGE


if __name__ == "__main__":
    raise SystemExit(main())
