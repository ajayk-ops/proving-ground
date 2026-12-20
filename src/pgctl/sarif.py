"""SARIF 2.1.0 export so GitHub code scanning (and any SARIF viewer) can ingest findings.

Only ``fail`` findings become results; passes are not alerts and open questions are reported
as tool notifications (they are gaps in evidence, not defects in the code).
"""

from __future__ import annotations

import hashlib
import posixpath
from typing import Any
from urllib.parse import quote

from pgctl import __version__

SARIF_VERSION = "2.1.0"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
LEVEL = {"critical": "error", "high": "error", "medium": "warning", "low": "note"}
# GitHub maps this CVSS-like number onto its own critical/high/medium/low buckets.
SECURITY_SEVERITY = {"critical": "9.5", "high": "8.0", "medium": "5.0", "low": "2.0"}


def _uri(path: str, prefix: str) -> str:
    """Repository-relative URI. ``..`` segments are dropped: a report must never point
    outside the repository root."""
    joined = posixpath.normpath(posixpath.join(prefix or ".", path))
    parts = [p for p in joined.split("/") if p not in ("", ".", "..")]
    return quote("/".join(parts))


def _location(item: dict[str, Any], prefix: str) -> dict[str, Any]:
    physical: dict[str, Any] = {
        "artifactLocation": {"uri": _uri(item["path"], prefix), "uriBaseId": "%SRCROOT%"}
    }
    if item.get("line"):
        physical["region"] = {"startLine": item["line"]}
        if item.get("excerpt"):
            physical["region"]["snippet"] = {"text": item["excerpt"]}
    return {"physicalLocation": physical}


def _rule_descriptor(finding: dict[str, Any]) -> dict[str, Any]:
    refs = finding["references"]
    help_md = f"**Why it matters.** {finding['rationale']}\n\n**Fix.** {finding['remediation']}"
    if refs:
        help_md += "\n\n" + "\n".join(f"- {r}" for r in refs)
    # SARIF tags must be unique (GitHub rejects the upload otherwise). The security pillar's own
    # name already is the "security" tag, so it must not be added a second time.
    tags = [finding["pillar"], "resilience"]
    descriptor: dict[str, Any] = {
        "id": finding["rule_id"],
        "name": finding["rule_id"].replace("-", ""),
        "shortDescription": {"text": finding["title"]},
        "fullDescription": {"text": finding["rationale"]},
        "help": {
            "text": f"{finding['rationale']} Fix: {finding['remediation']}",
            "markdown": help_md,
        },
        "defaultConfiguration": {"level": LEVEL[finding["severity"]]},
        "properties": {
            "tags": tags,
            "precision": "high",
            "problem.severity": LEVEL[finding["severity"]],
        },
    }
    if finding["pillar"] == "security":
        descriptor["properties"]["security-severity"] = SECURITY_SEVERITY[finding["severity"]]
    if refs:
        descriptor["helpUri"] = refs[0]
    return descriptor


def to_sarif(report: dict[str, Any], uri_prefix: str = "") -> dict[str, Any]:
    """Convert a ``pgctl.report/v1`` dict. ``uri_prefix`` is the target's path relative to the
    repository root, so evidence paths (relative to the target) resolve in code scanning."""
    findings = report["findings"]
    descriptors: dict[str, dict[str, Any]] = {}
    for f in findings:
        descriptors.setdefault(f["rule_id"], _rule_descriptor(f))
    rule_ids = sorted(descriptors)
    results = []
    notifications = []
    for f in findings:
        if f["status"] == "open_question":
            notifications.append(
                {
                    "level": "note",
                    "message": {"text": f"Open question {f['rule_id']}: {f.get('question', '')}"},
                    "descriptor": {"id": f["rule_id"]},
                }
            )
        if f["status"] != "fail":
            continue
        evidence = f["evidence"]
        first = evidence[0]
        note = first.get("note") or first.get("excerpt", "")
        fingerprint = hashlib.sha256(
            f"{f['rule_id']}|{f['resource']}|{first['path']}".encode()
        ).hexdigest()[:32]
        result: dict[str, Any] = {
            "ruleId": f["rule_id"],
            "ruleIndex": rule_ids.index(f["rule_id"]),
            "level": LEVEL[f["severity"]],
            "message": {"text": f"{f['title']} ({f['resource']}): {note}"},
            "locations": [_location(first, uri_prefix)],
            "partialFingerprints": {"pgctl/v1": fingerprint},
        }
        if len(evidence) > 1:
            result["relatedLocations"] = [
                {
                    "id": i,
                    **_location(item, uri_prefix),
                    "message": {"text": item.get("note") or ""},
                }
                for i, item in enumerate(evidence[1:], start=1)
            ]
        results.append(result)
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "pgctl",
                        "semanticVersion": __version__,
                        "rules": [descriptors[i] for i in rule_ids],
                    }
                },
                "results": results,
                "invocations": [
                    {"executionSuccessful": True, "toolExecutionNotifications": notifications}
                ],
                "columnKind": "utf16CodeUnits",
            }
        ],
    }
