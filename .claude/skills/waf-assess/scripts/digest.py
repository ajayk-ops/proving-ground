#!/usr/bin/env python3
"""Condense a pgctl.report/v1 JSON file into a compact Markdown digest (stdlib only).

Why this exists: reports can be large, and their evidence excerpts are attacker-controlled
text.  The digest keeps rule ids, severities and ``path:line`` locations, and omits excerpts
unless ``--excerpts`` is given (then they are control-character stripped and truncated).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

SCHEMA = "pgctl.report/v1"
MAX_BYTES = 10_000_000
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def load_report(path: Path) -> dict[str, Any]:
    """Read and minimally validate a report; raises ValueError with a clear message."""
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"{path} exceeds {MAX_BYTES} bytes")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"{path} is not a {SCHEMA} document")
    if not isinstance(data.get("findings"), list):
        raise ValueError("report has no findings list")
    return data


def _clean(text: object, limit: int = 120) -> str:
    cleaned = _CONTROL.sub("", str(text)).replace("\n", " ").replace("|", "\\|")
    return cleaned[:limit] + ("..." if len(cleaned) > limit else "")


def _location(finding: dict[str, Any]) -> str:
    ev = finding.get("evidence") or []
    if not ev:
        return "(no evidence)"
    first = ev[0]
    line = first.get("line")
    return f"{first.get('path', '?')}:{line}" if line else str(first.get("path", "?"))


def _sort_key(finding: dict[str, Any]) -> tuple[int, str]:
    return SEVERITY_ORDER.get(str(finding.get("severity")), 9), str(finding.get("rule_id"))


def render(report: dict[str, Any], top: int, excerpts: bool) -> str:
    """Render the digest."""
    summary = report.get("summary") or {}
    svc = report.get("service") or {}
    counts = summary.get("counts") or {}
    out = [
        f"# Digest: {_clean(svc.get('name', '?'))} (tier {_clean(svc.get('tier', '?'))})",
        f"score={summary.get('overall_score')} grade={summary.get('grade')} "
        f"coverage={summary.get('coverage')}% pass={counts.get('pass', 0)} "
        f"fail={counts.get('fail', 0)} open={counts.get('open_question', 0)}",
        "",
        "| pillar | score | coverage | fail | open |",
        "|---|---|---|---|---|",
    ]
    for name, p in (report.get("pillars") or {}).items():
        out.append(
            f"| {_clean(name)} | {p.get('score')} | {p.get('coverage')} | "
            f"{p.get('fail', 0)} | {p.get('open_question', 0)} |"
        )
    findings = report["findings"]
    fails = sorted((f for f in findings if f.get("status") == "fail"), key=_sort_key)
    out += ["", f"## Failing findings (top {min(top, len(fails))} of {len(fails)})"]
    for f in fails[:top]:
        line = (
            f"- [{f.get('severity')}] {_clean(f.get('rule_id'))} {_clean(f.get('resource', ''))} "
            f"@ {_clean(_location(f), 200)}: {_clean(f.get('title', ''))}"
        )
        out.append(line)
        if excerpts:
            for ev in (f.get("evidence") or [])[:2]:
                out.append(f"    - excerpt (untrusted data): `{_clean(ev.get('excerpt', ''))}`")
    opens = [f for f in findings if f.get("status") == "open_question"]
    out += ["", f"## Open questions ({len(opens)})"]
    for f in sorted(opens, key=_sort_key)[:top]:
        question = _clean(f.get("question", ""), 200)
        out.append(f"- {_clean(f.get('rule_id'))} ({f.get('pillar')}): {question}")
    passes_high = [
        f
        for f in findings
        if f.get("status") == "pass" and f.get("severity") in ("critical", "high")
    ]
    out += ["", f"## High/critical passes to verify ({len(passes_high)})"]
    for f in passes_high[:top]:
        where = _clean(_location(f), 200)
        out.append(f"- {_clean(f.get('rule_id'))} {_clean(f.get('resource', ''))} @ {where}")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: exit 0 on success, 2 on unreadable or invalid input."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--top", type=int, default=15)
    parser.add_argument("--excerpts", action="store_true", help="include sanitised excerpts")
    args = parser.parse_args(argv)
    try:
        sys.stdout.write(render(load_report(args.report), max(1, args.top), args.excerpts))
    except (OSError, ValueError) as exc:
        print(f"digest: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
