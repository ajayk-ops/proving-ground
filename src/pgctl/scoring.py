"""Scoring: the only place that turns findings into numbers.

Contract (see docs/evidence-model.md):

* pillar score    = 100 * weighted_pass / weighted_answered, severity-weighted
                    (critical 8, high 5, medium 3, low 1); ``None`` when nothing was answered
* pillar coverage = answered / (answered + open_question) as a percentage
* overall score   = mean of the pillar scores that have answers, weighted by ``PILLAR_WEIGHTS``
                    (renormalised over those pillars)
* grade           = A >= 90, B >= 80, C >= 70, D >= 60, else F; ``N/A`` when overall coverage
                    is below ``MIN_COVERAGE_FOR_GRADE`` or nothing was answered

Open questions never count as passes *or* failures: they lower coverage, and low coverage
suppresses the grade instead of flattering the score.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pgctl.models import PILLARS, SEVERITIES, SEVERITY_WEIGHT, Finding

MIN_COVERAGE_FOR_GRADE = 60.0

# Reliability and security carry the most weight for a resilience-focused assessment;
# fixed weights keep the overall score from being dominated by whichever pillar has the most
# rules (otherwise adding ten Kubernetes security rules would silently change every grade).
PILLAR_WEIGHTS: dict[str, float] = {
    "operational_excellence": 0.20,
    "reliability": 0.25,
    "security": 0.25,
    "performance": 0.15,
    "cost": 0.15,
}

GRADE_THRESHOLDS: tuple[tuple[float, str], ...] = ((90, "A"), (80, "B"), (70, "C"), (60, "D"))


def _pct(numerator: float, denominator: float) -> float:
    return round(100.0 * numerator / denominator, 1)


def grade_for(score: float | None, coverage: float) -> str:
    if score is None or coverage < MIN_COVERAGE_FOR_GRADE:
        return "N/A"
    for threshold, letter in GRADE_THRESHOLDS:
        if score >= threshold:
            return letter
    return "F"


def pillar_summary(findings: Iterable[Finding]) -> dict[str, dict[str, Any]]:
    """Per-pillar score/coverage/counts. Every pillar key is always present."""
    out: dict[str, dict[str, Any]] = {}
    for pillar in PILLARS:
        group = [f for f in findings if f.pillar == pillar]
        counts = {
            s: sum(1 for f in group if f.status == s) for s in ("pass", "fail", "open_question")
        }
        answered = counts["pass"] + counts["fail"]
        weighted_pass = sum(SEVERITY_WEIGHT[f.severity] for f in group if f.status == "pass")
        weighted_answered = sum(
            SEVERITY_WEIGHT[f.severity] for f in group if f.status in ("pass", "fail")
        )
        out[pillar] = {
            "score": _pct(weighted_pass, weighted_answered) if weighted_answered else None,
            "coverage": _pct(answered, answered + counts["open_question"]) if group else 0.0,
            **counts,
        }
    return out


def overall_score(pillars: dict[str, dict[str, Any]]) -> float | None:
    scored = {p: v["score"] for p, v in pillars.items() if v["score"] is not None}
    if not scored:
        return None
    total_weight = sum(PILLAR_WEIGHTS[p] for p in scored)
    return round(sum(PILLAR_WEIGHTS[p] * s for p, s in scored.items()) / total_weight, 1)


def summarize(findings: list[Finding]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Return the report ``summary`` block and the ``pillars`` block."""
    pillars = pillar_summary(findings)
    counts = {
        s: sum(1 for f in findings if f.status == s) for s in ("pass", "fail", "open_question")
    }
    answered = counts["pass"] + counts["fail"]
    coverage = _pct(answered, answered + counts["open_question"]) if findings else 0.0
    score = overall_score(pillars)
    by_severity = {
        sev: sum(1 for f in findings if f.status == "fail" and f.severity == sev)
        for sev in SEVERITIES
    }
    summary = {
        "overall_score": score,
        "grade": grade_for(score, coverage),
        "coverage": coverage,
        "counts": counts,
        "by_severity": by_severity,
    }
    return summary, pillars
