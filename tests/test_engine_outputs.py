"""Output renderers: SARIF 2.1.0, the self-contained HTML scorecard, CSV/Markdown safety."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import re
import shutil
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

from pgctl.api import assess
from pgctl.report import (
    evidence_map_csv,
    evidence_map_md,
    open_questions_md,
    render_text,
    risks_and_gaps_md,
    scorecard_html,
)
from pgctl.sarif import to_sarif

GOLD = Path(__file__).parent / "fixtures" / "engine" / "gold"
VOID = {"meta", "input", "link", "br", "rect", "line", "polygon", "circle", "img", "hr"}


@pytest.fixture(scope="module")
def broken_report(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("o") / "t"
    shutil.copytree(GOLD, root)
    app = root / "k8s" / "app.yaml"
    app.write_text(app.read_text().replace("privileged: false", "privileged: true"))
    (root / "Dockerfile").unlink()  # leaves IMG-* as open questions
    return assess(str(root))


# --- SARIF ------------------------------------------------------------------------------


def test_sarif_shape_is_what_code_scanning_expects(broken_report: dict[str, Any]) -> None:
    sarif = to_sarif(broken_report)
    assert sarif["version"] == "2.1.0"
    assert sarif["$schema"].endswith("sarif-2.1.0.json")
    (run,) = sarif["runs"]
    driver = run["tool"]["driver"]
    rule_ids = [r["id"] for r in driver["rules"]]
    assert driver["name"] == "pgctl"
    assert rule_ids == sorted(set(rule_ids))
    assert len(run["results"]) == 1  # only the failing finding becomes an alert
    result = run["results"][0]
    assert result["ruleId"] == "K8S-SEC-004"
    assert driver["rules"][result["ruleIndex"]]["id"] == "K8S-SEC-004"
    assert result["level"] == "error"  # critical -> error
    location = result["locations"][0]["physicalLocation"]
    assert location["artifactLocation"]["uri"] == "k8s/app.yaml"
    assert location["region"]["startLine"] > 0
    assert result["partialFingerprints"]["pgctl/v1"]
    descriptor = driver["rules"][result["ruleIndex"]]
    assert descriptor["properties"]["security-severity"] == "9.5"
    assert descriptor["helpUri"].startswith("https://")
    notes = run["invocations"][0]["toolExecutionNotifications"]
    assert notes
    assert all(n["message"]["text"].startswith("Open question IMG-") for n in notes)


@pytest.mark.parametrize(
    ("severity", "level"),
    [("critical", "error"), ("high", "error"), ("medium", "warning"), ("low", "note")],
)
def test_sarif_level_mapping(severity: str, level: str) -> None:
    finding = {
        "rule_id": "X-001", "title": "t", "pillar": "cost", "severity": severity,
        "status": "fail", "resource": "R/x", "rationale": "r", "remediation": "m",
        "references": [],
        "evidence": [{"kind": "k", "path": "a.yaml", "line": None, "excerpt": "e"}],
    }  # fmt: skip
    run = to_sarif({"findings": [finding]})["runs"][0]
    assert run["results"][0]["level"] == level
    assert "region" not in run["results"][0]["locations"][0]["physicalLocation"]
    assert "security-severity" not in run["tool"]["driver"]["rules"][0]["properties"]


def test_sarif_uris_are_relative_prefixed_and_never_escape_the_repo() -> None:
    def finding(path: str) -> dict[str, Any]:
        return {
            "rule_id": "X-001", "title": "t", "pillar": "cost", "severity": "low",
            "status": "fail", "resource": "R/x", "rationale": "r", "remediation": "m",
            "references": [],
            "evidence": [{"kind": "k", "path": path, "line": 3, "excerpt": "e"}],
        }  # fmt: skip

    def uri(path: str, prefix: str) -> str:
        result = to_sarif({"findings": [finding(path)]}, prefix)["runs"][0]["results"][0]
        return str(result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"])

    assert uri("k8s/app.yaml", "examples/shop-api/after") == "examples/shop-api/after/k8s/app.yaml"
    assert uri("../../etc/passwd", "") == "etc/passwd"
    assert uri("/abs/path.yaml", "") == "abs/path.yaml"
    assert uri("has space.yaml", "") == "has%20space.yaml"


def test_sarif_related_locations_carry_extra_evidence() -> None:
    items = [
        {"kind": "k", "path": f"{n}.yaml", "line": n, "excerpt": "e", "note": f"n{n}"}
        for n in (1, 2, 3)
    ]
    finding = {
        "rule_id": "X-001", "title": "t", "pillar": "cost", "severity": "low", "status": "fail",
        "resource": "R/x", "rationale": "r", "remediation": "m", "references": [],
        "evidence": items,
    }  # fmt: skip
    result = to_sarif({"findings": [finding]})["runs"][0]["results"][0]
    assert [r["id"] for r in result["relatedLocations"]] == [1, 2]


# --- HTML --------------------------------------------------------------------------------


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))
        if tag == "a":
            self.links.append(dict(attrs).get("href") or "")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unexpected </{tag}> with {self.stack[-3:]}")
        else:
            self.stack.pop()


def test_html_is_well_formed_self_contained_and_accessible(broken_report: dict[str, Any]) -> None:
    html = scorecard_html(broken_report)
    parsed = _Collector()
    parsed.feed(html)
    assert parsed.errors == []
    assert parsed.stack == []
    names = [t for t, _ in parsed.tags]
    assert html.startswith("<!doctype html>")
    assert "prefers-color-scheme:dark" in html.replace(" ", "")
    assert 'name="viewport"' in html
    assert 'lang="en"' in html
    # No way to load anything from outside the file.
    assert "link" not in names
    assert not any(t == "script" and "src" in a for t, a in parsed.tags)
    assert not any(t == "img" for t in names)
    assert "@import" not in html
    assert not re.search(r"url\(\s*['\"]?https?:", html)
    assert re.search(r'http-equiv="Content-Security-Policy"', html)
    # Every outbound link is a rule reference from the report itself.
    allowed = {ref for f in broken_report["findings"] for ref in f["references"]}
    assert parsed.links
    assert set(parsed.links) <= allowed
    # Radar chart: one label per pillar, with an accessible name.
    assert html.count('class="radar"') == 1
    assert 'role="img"' in html
    assert html.count("<tspan") == 5
    # Sortable, filterable table.
    assert 'id="findings"' in html
    assert html.count('<button type="button">') == 6


def test_csp_hashes_match_the_inline_style_and_script(broken_report: dict[str, Any]) -> None:
    html = scorecard_html(broken_report)
    csp = re.search(r'Content-Security-Policy" content="([^"]+)"', html)
    assert csp
    policy = unescape(csp.group(1))  # the attribute is HTML-escaped; browsers unescape it
    style = re.search(r"<style>(.*?)</style>", html, re.S)
    script = re.search(r"<script>(.*?)</script>", html, re.S)
    assert style
    assert script
    for body, directive in ((style.group(1), "style-src"), (script.group(1), "script-src")):
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        assert f"{directive} 'sha256-{digest}'" in policy
    assert "default-src 'none'" in policy
    assert "'unsafe-inline'" not in policy


def test_html_escapes_text_that_came_from_scanned_files(broken_report: dict[str, Any]) -> None:
    hostile = "<script>alert(1)</script><img src=x onerror=alert(1)>"
    report = {**broken_report, "target": hostile, "warnings": [hostile]}
    report["findings"] = [
        {**f, "resource": hostile, "evidence": [{**e, "excerpt": hostile} for e in f["evidence"]]}
        for f in broken_report["findings"]
    ]
    html = scorecard_html(report)
    assert hostile not in html
    assert "<script>alert" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert len(re.findall(r"<script", html)) == 1  # only our own inline script


def test_html_handles_na_grade_and_unscored_pillars() -> None:
    report = assess(str(GOLD / "k8s"))
    html = scorecard_html(report)
    assert report["summary"]["grade"] == "N/A"
    assert "Grade withheld" in html
    assert 'class="letter NA"' in html


# --- Markdown / CSV / text ---------------------------------------------------------------


def test_csv_neutralises_spreadsheet_formulas(broken_report: dict[str, Any]) -> None:
    evil = '=HYPERLINK("https://example.com","x")'
    report = {**broken_report}
    report["findings"] = [
        {**f, "evidence": [{**e, "excerpt": evil, "note": "+cmd"} for e in f["evidence"]]}
        for f in broken_report["findings"]
    ]
    rows = list(csv.reader(io.StringIO(evidence_map_csv(report))))
    header, body = rows[0], rows[1:]
    assert header[:3] == ["rule_id", "status", "severity"]
    excerpts = {r[header.index("excerpt")] for r in body if r[header.index("excerpt")]}
    assert excerpts == {"'" + evil}
    cited = [r for r in body if r[header.index("path")]]
    assert {r[header.index("note")] for r in cited} == {"'+cmd"}
    assert all(len(r) == len(header) for r in rows)


def test_every_csv_row_for_evidence_has_a_sha256(broken_report: dict[str, Any]) -> None:
    rows = list(csv.DictReader(io.StringIO(evidence_map_csv(broken_report))))
    cited = [r for r in rows if r["path"]]
    assert cited
    assert all(len(r["sha256"]) == 64 for r in cited)
    open_rows = [r for r in rows if r["status"] == "open_question"]
    assert open_rows
    assert all(not r["path"] for r in open_rows)


def test_markdown_tables_cannot_be_broken_by_file_content(broken_report: dict[str, Any]) -> None:
    report = {**broken_report}
    report["findings"] = [
        {**f, "evidence": [{**e, "excerpt": "a | b `c`\n# heading"} for e in f["evidence"]]}
        for f in broken_report["findings"]
    ]
    text = evidence_map_md(report)
    assert "a \\| b 'c' # heading" in text
    assert "\n# heading" not in text


def test_markdown_reports_cover_failures_gaps_and_inventory(broken_report: dict[str, Any]) -> None:
    risks = risks_and_gaps_md(broken_report)
    assert "## Critical (1)" in risks
    assert "K8S-SEC-004" in risks
    assert "k8s/app.yaml:" in risks
    questions = open_questions_md(broken_report)
    assert "IMG-001" in questions
    assert "| Rule | Pillar | Severity | Blocks | Question |" in questions
    inventory = evidence_map_md(broken_report)
    assert "## Evidence inventory" in inventory
    assert all(i["sha256"][:16] in inventory for i in broken_report["evidence_inventory"])
    clean = assess(str(GOLD))
    assert "No failing findings" in risks_and_gaps_md(clean)
    assert "None. Every applicable rule" in open_questions_md(clean)


def test_text_rendering_truncates_long_failure_lists() -> None:
    report = assess(str(GOLD / "k8s"))
    report["findings"] = [
        {**f, "status": "fail", "evidence": [{"kind": "k", "path": "a", "line": 1, "excerpt": "e"}]}
        for f in report["findings"]
    ]
    report["warnings"] = ["something odd"]
    text = render_text(report, max_findings=3)
    assert "and 45 more" in text or "more (see risks-and-gaps.md)" in text
    assert "warning: something odd" in text


def test_scorecard_layout_guards_against_clipping() -> None:
    """Regression for a render check at 1280px and 420px: radar labels and table cells fit.

    Pixel layout cannot be asserted here; these pin the CSS/SVG choices that fixed it.
    """
    html = scorecard_html(assess(str(GOLD)))
    assert 'viewBox="0 0 380 290"' in html  # room for the "Reliability" label right of centre
    assert '<td class="c-rule"' in html
    assert ".c-rule{white-space:nowrap}" in html
    assert ".c-find{min-width:20rem;overflow-wrap:anywhere}" in html
    assert "max-width:640px" in html  # stacked cards instead of a cut-off table
    assert html.count('class="tablewrap"') == 2  # findings and inventory both scroll, not clip


def test_sarif_rule_tags_are_unique() -> None:
    """GitHub code scanning rejects a SARIF file whose rule tags repeat (schema: uniqueItems)."""
    rules = to_sarif(assess(str(GOLD)), "")["runs"][0]["tool"]["driver"]["rules"]
    assert rules
    for rule in rules:
        tags = rule["properties"]["tags"]
        assert len(tags) == len(set(tags)), rule["id"]
    security_rule = next(r for r in rules if r["id"].startswith("K8S-SEC"))
    assert "security" in security_rule["properties"]["tags"]
