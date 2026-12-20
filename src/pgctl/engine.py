"""Assessment orchestration: evidence + rules -> findings -> scored report.

The engine is deterministic by construction: no network, no clock (unless asked), no
randomness, stable ordering. Identical inputs yield byte-identical ``report.json``.
"""

from __future__ import annotations

import datetime as dt
import os
from typing import Any

from pgctl import __version__
from pgctl.evidence import load_evidence
from pgctl.models import SCHEMA, EvidenceSet, Finding, Rule, RuleError
from pgctl.rules import PYTHON_RULES, Context, Outcome, evaluate_rule, load_rules
from pgctl.scoring import summarize


def _finding(rule: Rule, outcome: Outcome) -> Finding:
    return Finding(
        rule_id=rule.id,
        title=rule.title,
        pillar=rule.pillar,
        severity=rule.severity,
        status=outcome.status,
        resource=outcome.resource,
        evidence=tuple(outcome.evidence),
        rationale=rule.rationale,
        remediation=rule.remediation,
        references=rule.references,
        question=(outcome.question or rule.question) if outcome.status == "open_question" else None,
    )


def evaluate(rules: list[Rule], evidence: EvidenceSet) -> tuple[list[Finding], list[str]]:
    """Run every rule; return findings plus the ids of rules that did not apply."""
    unknown = sorted({r.python for r in rules if r.python and r.python not in PYTHON_RULES})
    if unknown:
        raise RuleError(f"rules reference unknown python checks: {unknown}")
    ctx = Context(evidence)
    findings: list[Finding] = []
    not_applicable: list[str] = []
    for rule in rules:
        outcomes = evaluate_rule(rule, ctx)
        if not outcomes:
            not_applicable.append(rule.id)
        findings.extend(_finding(rule, o) for o in outcomes)
    findings.sort(key=lambda f: (f.rule_id, f.resource, f.status))
    return findings, sorted(not_applicable)


def run(
    target: str,
    service_file: str | None = None,
    rules_dir: str | None = None,
    deterministic: bool = True,
) -> dict[str, Any]:
    """Assess ``target`` and return the ``pgctl.report/v1`` dict."""
    evidence = load_evidence(target, service_file)
    rules = load_rules(rules_dir)
    findings, not_applicable = evaluate(rules, evidence)
    summary, pillars = summarize(findings)
    summary["not_applicable"] = len(not_applicable)
    summary["rules_total"] = len(rules)
    svc = evidence.service
    meta = svc.data.get("metadata", {}) if svc is not None else {}
    stamp = None if deterministic else dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    return {
        "schema": SCHEMA,
        "generated_at": stamp,
        "tool": {"name": "pgctl", "version": __version__},
        "target": target.replace(os.sep, "/"),
        "service": {
            "name": meta.get("name"),
            "tier": meta.get("tier"),
            "owner": meta.get("owner"),
        },
        "summary": summary,
        "pillars": pillars,
        "findings": [f.to_dict() for f in findings],
        "evidence_inventory": evidence.inventory(),
        "not_applicable_rules": not_applicable,
        "warnings": list(evidence.warnings),
    }
