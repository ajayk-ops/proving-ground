"""Human-facing renderings of a ``pgctl.report/v1`` dict.

Everything here is a pure function of the report (no I/O except ``write_outputs``).
Text that originates in scanned files (excerpts, resource names, notes) is *data*: it is
escaped for HTML, neutralised for Markdown tables, and defused against spreadsheet formula
injection in CSV.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import html
import io
import json
import math
import os
from typing import Any

from pgctl.models import PILLARS, SEVERITIES, Rule

PILLAR_LABEL = {
    "operational_excellence": "Operational excellence",
    "reliability": "Reliability",
    "security": "Security",
    "performance": "Performance",
    "cost": "Cost",
}
_STATUS_ORDER = {"fail": 0, "open_question": 1, "pass": 2}
_SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
_STATUS_LABEL = {"pass": "Pass", "fail": "Fail", "open_question": "Open question"}
_STATUS_ICON = {"pass": "\u2713", "fail": "\u2717", "open_question": "?"}

OUTPUT_FILES = (
    "report.json",
    "evidence-map.md",
    "evidence-map.csv",
    "risks-and-gaps.md",
    "open-questions.md",
    "scorecard.html",
)


def sorted_findings(report: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(
        report["findings"],
        key=lambda f: (
            _STATUS_ORDER[f["status"]],
            _SEV_RANK[f["severity"]],
            f["rule_id"],
            f["resource"],
        ),
    )


def _loc(item: dict[str, Any]) -> str:
    return f"{item['path']}:{item['line']}" if item.get("line") else item["path"]


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:g}"


# --- Plain text (CLI) -----------------------------------------------------------------


def render_text(report: dict[str, Any], max_findings: int = 25) -> str:
    s = report["summary"]
    svc = report.get("service") or {}
    name = svc.get("name") or report["target"]
    counts = s["counts"]
    lines = [
        f"Proving Ground assessment: {name}",
        f"  target   {report['target']}",
        f"  score    {_fmt(s['overall_score'])}/100   grade {s['grade']}   "
        f"coverage {s['coverage']:g}%",
        f"  findings pass {counts['pass']}  fail {counts['fail']}  "
        f"open questions {counts['open_question']}  (rules not applicable: "
        f"{s.get('not_applicable', 0)})",
        "",
        f"  {'pillar':<24}{'score':>7}{'coverage':>10}{'pass':>6}{'fail':>6}{'open':>6}",
    ]
    for pillar in PILLARS:
        p = report["pillars"][pillar]
        lines.append(
            f"  {PILLAR_LABEL[pillar]:<24}{_fmt(p['score']):>7}{p['coverage']:>9g}%"
            f"{p['pass']:>6}{p['fail']:>6}{p['open_question']:>6}"
        )
    fails = [f for f in sorted_findings(report) if f["status"] == "fail"]
    if fails:
        lines += ["", f"Failing findings ({len(fails)}):"]
        for f in fails[:max_findings]:
            lines.append(
                f"  [{f['severity']:<8}] {f['rule_id']:<12} {f['resource']}  "
                f"{_loc(f['evidence'][0])}\n             {f['title']}"
            )
        if len(fails) > max_findings:
            lines.append(f"  ... and {len(fails) - max_findings} more (see risks-and-gaps.md)")
    if counts["open_question"]:
        lines += ["", f"Open questions: {counts['open_question']} (see open-questions.md)"]
    for warning in report.get("warnings", []):
        lines.append(f"warning: {warning}")
    return "\n".join(lines)


# --- Markdown / CSV -------------------------------------------------------------------


def _md_cell(text: object) -> str:
    cleaned = " ".join(str(text).split()).replace("|", "\\|").replace("`", "'")
    return cleaned


def _code(text: object) -> str:
    return f"`{_md_cell(text)}`" if str(text).strip() else ""


def evidence_map_md(report: dict[str, Any]) -> str:
    out = [
        "# Evidence map",
        "",
        "Every verdict below cites the evidence it rests on. A rule without evidence is an "
        "open question, never a pass.",
        "",
        "## Evidence inventory",
        "",
        "| Kind | File | Items | sha256 |",
        "|---|---|---|---|",
    ]
    for inv in report["evidence_inventory"]:
        out.append(
            f"| {inv['kind']} | {_code(inv['path'])} | {inv['items']} | `{inv['sha256'][:16]}...` |"
        )
    out += [
        "",
        "## Findings",
        "",
        "| Rule | Status | Severity | Resource | Evidence | Excerpt | Note |",
    ]
    out.append("|---|---|---|---|---|---|---|")
    for f in sorted_findings(report):
        status = f"{_STATUS_ICON[f['status']]} {_STATUS_LABEL[f['status']]}"
        if not f["evidence"]:
            out.append(
                f"| {f['rule_id']} | {status} | {f['severity']} | {_code(f['resource'])} "
                f"| - | - | {_md_cell(f.get('question', ''))} |"
            )
            continue
        for item in f["evidence"]:
            note = _md_cell(item.get("note", ""))
            out.append(
                f"| {f['rule_id']} | {status} | {f['severity']} | {_code(f['resource'])} "
                f"| {_code(_loc(item))} | {_code(item['excerpt'])} | {note} |"
            )
    return "\n".join(out) + "\n"


def _csv_safe(value: object) -> str:
    """Prefix cells that a spreadsheet would treat as formulas (OWASP CSV injection)."""
    text = str(value) if value is not None else ""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def evidence_map_csv(report: dict[str, Any]) -> str:
    sha = {(i["path"], i["kind"]): i["sha256"] for i in report["evidence_inventory"]}
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        ["rule_id", "status", "severity", "pillar", "resource", "kind", "path", "line",
         "sha256", "excerpt", "note"]
    )  # fmt: skip
    for f in sorted_findings(report):
        items = f["evidence"] or [None]
        for item in items:
            if item is None:
                row = ["", "", "", "", "", f.get("question", "")]
            else:
                digest = sha.get((item["path"], item["kind"]), "")
                row = [item["kind"], item["path"], item["line"] or "", digest]
                row += [item["excerpt"], item.get("note", "")]
            writer.writerow(
                [
                    _csv_safe(v)
                    for v in [
                        f["rule_id"],
                        f["status"],
                        f["severity"],
                        f["pillar"],
                        f["resource"],
                        *row,
                    ]
                ]
            )
    return buf.getvalue()


def risks_and_gaps_md(report: dict[str, Any]) -> str:
    s = report["summary"]
    fails = [f for f in sorted_findings(report) if f["status"] == "fail"]
    out = [
        "# Risks and gaps",
        "",
        f"Score **{_fmt(s['overall_score'])}/100**, grade **{s['grade']}**, evidence coverage "
        f"**{s['coverage']:g}%**. {s['counts']['fail']} failing, {s['counts']['pass']} passing, "
        f"{s['counts']['open_question']} open question(s).",
        "",
    ]
    for sev in SEVERITIES:
        group = [f for f in fails if f["severity"] == sev]
        if not group:
            continue
        out += [f"## {sev.capitalize()} ({len(group)})", ""]
        for f in group:
            out += [
                f"### {f['rule_id']}: {f['title']}",
                "",
                f"- **Resource:** {_code(f['resource'])}  **Pillar:** {PILLAR_LABEL[f['pillar']]}",
                f"- **Why it matters:** {_md_cell(f['rationale'])}",
                f"- **Fix:** {_md_cell(f['remediation'])}",
                "- **Evidence:**",
            ]
            for item in f["evidence"]:
                note = f" - {_md_cell(item['note'])}" if item.get("note") else ""
                out.append(f"  - {_code(_loc(item))} {_code(item['excerpt'])}{note}")
            out.append("- **References:** " + ", ".join(f["references"]))
            out.append("")
    if not fails:
        out += ["No failing findings in the evidence provided.", ""]
    gaps = [f for f in report["findings"] if f["status"] == "open_question"]
    out += ["## Gaps in the evidence", ""]
    if gaps or report.get("warnings"):
        out.append(
            f"{len(gaps)} rule(s) could not be answered; see `open-questions.md`. "
            "They lower coverage and are not counted as passes."
        )
        out += [f"- warning: {_md_cell(w)}" for w in report.get("warnings", [])]
    else:
        out.append("None: every applicable rule had evidence.")
    na = report.get("not_applicable_rules", [])
    if na:
        out += ["", f"Rules not applicable to this evidence ({len(na)}): " + ", ".join(na)]
    return "\n".join(out) + "\n"


def open_questions_md(report: dict[str, Any]) -> str:
    gaps = [f for f in sorted_findings(report) if f["status"] == "open_question"]
    out = [
        "# Open questions",
        "",
        "These rules could not be verified from the evidence provided. Answer them by adding "
        "evidence to the assessed tree; they are never silently counted as passes.",
        "",
    ]
    if not gaps:
        return "\n".join([*out, "None. Every applicable rule was answered from evidence.", ""])
    out += ["| Rule | Pillar | Severity | Blocks | Question |", "|---|---|---|---|---|"]
    for f in gaps:
        out.append(
            f"| {f['rule_id']} | {PILLAR_LABEL[f['pillar']]} | {f['severity']} "
            f"| {_md_cell(f['title'])} | {_md_cell(f.get('question', ''))} |"
        )
    return "\n".join(out) + "\n"


# --- Rule documentation ---------------------------------------------------------------


def rules_markdown(rules: list[Rule]) -> str:
    """The table committed as docs/rules.md (regenerate: ``pgctl rules list --format md``)."""
    out = [
        "# Rule catalogue",
        "",
        "<!-- Generated by `pgctl rules list --format md`; do not edit by hand. -->",
        "",
        f"{len(rules)} rules across five pillars. `requires` lists the evidence kinds a rule "
        "needs; if one is absent the rule yields an open question instead of a verdict. "
        "Run `pgctl rules explain <ID>` for rationale, remediation and references.",
        "",
        "| ID | Pillar | Severity | Title | Requires | Type |",
        "|---|---|---|---|---|---|",
    ]
    for r in rules:
        kind = "python" if r.python else "declarative"
        out.append(
            f"| {r.id} | {PILLAR_LABEL[r.pillar]} | {r.severity} | {_md_cell(r.title)} "
            f"| {', '.join(r.requires)} | {kind} |"
        )
    return "\n".join(out) + "\n"


def explain_text(rule: Rule) -> str:
    kind = f"python check '{rule.python}'" if rule.python else "declarative (YAML DSL)"
    lines = [
        f"{rule.id}  {rule.title}",
        f"  pillar     {PILLAR_LABEL[rule.pillar]}",
        f"  severity   {rule.severity}",
        f"  requires   {', '.join(rule.requires)}",
        f"  type       {kind}",
        f"  source     {rule.source}",
        "",
        f"Why it matters\n  {rule.rationale}",
        f"\nRemediation\n  {rule.remediation}",
        f"\nQuestion asked when evidence is missing\n  {rule.question}",
        "\nReferences",
        *[f"  {ref}" for ref in rule.references],
    ]
    return "\n".join(lines)


# --- HTML scorecard -------------------------------------------------------------------

_CSS = """
:root{color-scheme:light dark;--bg:#fff;--surface:#f6f8fa;--border:#d0d7de;--text:#1f2328;
--muted:#59636e;--accent:#0969da;--pass:#1a7f37;--fail:#cf222e;--open:#6639ba;
--crit:#a40e26;--crit-bg:#ffebe9;--high:#9a3d00;--high-bg:#fff1e5;--med:#7d5e00;
--med-bg:#fff8c5;--low:#4b5563;--low-bg:#eaeef2;--grid:#d0d7de}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--surface:#151b23;--border:#30363d;
--text:#e6edf3;--muted:#9198a1;--accent:#4493f8;--pass:#3fb950;--fail:#ff7b72;--open:#b392f0;
--crit:#ff8182;--crit-bg:#3d1418;--high:#ffa657;--high-bg:#3a2112;--med:#e3b341;
--med-bg:#392d0e;--low:#b1bac4;--low-bg:#21262d;--grid:#30363d}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,-apple-system,
"Segoe UI",Roboto,sans-serif}
main{max-width:1120px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:1.5rem;margin:0}h2{font-size:1.05rem;margin:0 0 12px}
code,.mono{font:13px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
a{color:var(--accent)}
.sub{color:var(--muted);margin:4px 0 20px;overflow-wrap:anywhere}
.grid{display:grid;grid-template-columns:minmax(0,.8fr) minmax(0,1.1fr) minmax(0,1.3fr);
gap:16px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:16px}
.grade{display:flex;flex-direction:column;align-items:center;justify-content:center;
text-align:center}
.grade .letter{font-size:4.5rem;font-weight:700;line-height:1}
.grade .letter.A,.grade .letter.B{color:var(--pass)}.grade .letter.C,
.grade .letter.D{color:var(--med)}
.grade .letter.F{color:var(--fail)}.grade .letter.NA{color:var(--muted);font-size:3rem}
.grade p{margin:6px 0 0;color:var(--muted)}.grade strong{color:var(--text);font-size:1.25rem}
.radar{width:100%;height:auto}.radar .ring{fill:none;stroke:var(--grid)}
.radar .axis{stroke:var(--grid)}.radar .area{fill:var(--accent);fill-opacity:.22;
stroke:var(--accent);
stroke-width:2}.radar .dot{fill:var(--accent)}.radar text{fill:var(--text);font-size:14px}
.radar .val{fill:var(--muted)}
.pillars{list-style:none;margin:0;padding:0;display:grid;gap:12px}
.pillars li{display:grid;gap:4px}.row{display:flex;justify-content:space-between;gap:8px}
.row .num{font-variant-numeric:tabular-nums;font-weight:600}
.bar{height:8px;border-radius:4px;background:var(--border);overflow:hidden}
.bar svg{display:block;width:100%;height:8px}.bar .fg{fill:var(--accent)}
.meta{color:var(--muted);font-size:.85rem}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}
.chip{border:1px solid var(--border);border-radius:999px;padding:2px 10px;font-size:.85rem;
background:var(--surface)}
.sev{display:inline-block;border-radius:6px;padding:0 8px;font-size:.8rem;font-weight:600;
border:1px solid currentColor}
.sev.critical{color:var(--crit);background:var(--crit-bg)}.sev.high{color:var(--high);
background:var(--high-bg)}
.sev.medium{color:var(--med);background:var(--med-bg)}.sev.low{color:var(--low);
background:var(--low-bg)}
.st{font-weight:600;white-space:nowrap}.st.pass{color:var(--pass)}.st.fail{color:var(--fail)}
.st.open_question{color:var(--open)}
.tools{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0 8px}
.tools input,.tools select{background:var(--bg);color:var(--text);
border:1px solid var(--border);
border-radius:8px;padding:6px 10px;font:inherit}
.tools input{flex:1;min-width:200px}
.tablewrap{overflow-x:auto;border:1px solid var(--border);border-radius:12px}
table{border-collapse:collapse;width:100%;min-width:900px}
.c-rule{white-space:nowrap}.c-res{min-width:11rem;overflow-wrap:anywhere}
.c-pillar{min-width:7.5rem}.c-find{min-width:20rem;overflow-wrap:anywhere}
.inv table{min-width:0}.inv code{overflow-wrap:anywhere}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--border);vertical-align:top}
th{background:var(--surface);position:sticky;top:0;white-space:nowrap}
th button{all:unset;cursor:pointer;font-weight:600}th button:focus-visible,
summary:focus-visible,
.tools :focus-visible{outline:2px solid var(--accent);outline-offset:2px}
th[aria-sort=ascending] button::after{content:" \\25B2"}
th[aria-sort=descending] button::after{content:" \\25BC"}
tr:last-child td{border-bottom:0}summary{cursor:pointer;font-weight:600}
.detail{margin:8px 0 0;color:var(--muted)}.detail p{margin:6px 0}
.detail ul{margin:4px 0;padding-left:20px}.detail code{color:var(--text);overflow-wrap:anywhere}
details.inv{margin-top:24px}.warn{color:var(--med)}
footer{margin-top:32px;color:var(--muted);font-size:.85rem}
@media (max-width:860px){.grid{grid-template-columns:1fr}}
/* Narrow screens: findings become stacked cards so no column is ever cut off (sorting is
   desktop-only; the filters still work). */
@media (max-width:640px){#findings{min-width:0}#findings thead{display:none}
#findings,#findings tbody{display:block}
#findings tr{display:flex;flex-wrap:wrap;gap:2px 12px;padding:10px 12px;
border-bottom:1px solid var(--border)}
#findings td{display:block;border:0;padding:0}
#findings .c-res,#findings .c-find{flex-basis:100%;min-width:0}}
@media print{.tools{display:none}.tablewrap{overflow:visible}}
"""

_JS = """
(function(){
var table=document.getElementById('findings'),body=table.tBodies[0];
var rows=Array.prototype.slice.call(body.rows);
var q=document.getElementById('q'),fs=document.getElementById('f-status'),
fv=document.getElementById('f-sev'),fp=document.getElementById('f-pillar'),
count=document.getElementById('shown');
function apply(){
var t=q.value.toLowerCase(),shown=0;
rows.forEach(function(r){
var ok=(!fs.value||r.dataset.status===fs.value)&&(!fv.value||r.dataset.severity===fv.value)
&&(!fp.value||r.dataset.pillar===fp.value)&&(!t||r.textContent.toLowerCase().indexOf(t)>-1);
r.hidden=!ok;if(ok){shown++;}});
count.textContent=shown+' of '+rows.length+' findings shown';}
[q,fs,fv,fp].forEach(function(e){e.addEventListener('input',apply);});
Array.prototype.forEach.call(table.tHead.rows[0].cells,function(th,i){
var b=th.querySelector('button');if(!b){return;}
b.addEventListener('click',function(){
var asc=th.getAttribute('aria-sort')!=='ascending';
Array.prototype.forEach.call(th.parentNode.cells,function(c){c.removeAttribute('aria-sort');});
th.setAttribute('aria-sort',asc?'ascending':'descending');
rows.sort(function(a,c){
var x=a.cells[i].dataset.sort,y=c.cells[i].dataset.sort,n=parseFloat(x)-parseFloat(y);
var d=isNaN(n)?x.localeCompare(y):n;return asc?d:-d;});
rows.forEach(function(r){body.appendChild(r);});});});
apply();
})();
"""


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _radar_svg(report: dict[str, Any]) -> str:
    # Wide viewBox: labels sit outside the outer ring and "Reliability" must fit to the right.
    cx, cy, radius = 190, 140, 95
    count = len(PILLARS)

    def point(index: int, fraction: float) -> tuple[float, float]:
        angle = -math.pi / 2 + 2 * math.pi * index / count
        return cx + radius * fraction * math.cos(angle), cy + radius * fraction * math.sin(angle)

    parts = ['<svg class="radar" viewBox="0 0 380 290" role="img" aria-labelledby="rt rd">']
    parts.append(
        '<title id="rt">Pillar score radar</title><desc id="rd">'
        + _e("; ".join(f"{PILLAR_LABEL[p]} {_fmt(report['pillars'][p]['score'])}" for p in PILLARS))
        + "</desc>"
    )
    for step in (0.25, 0.5, 0.75, 1.0):
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (point(i, step) for i in range(count)))
        parts.append(f'<polygon class="ring" points="{pts}"/>')
    for i in range(count):
        x, y = point(i, 1.0)
        parts.append(f'<line class="axis" x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}"/>')
    values = [(report["pillars"][p]["score"] or 0.0) / 100.0 for p in PILLARS]
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in (point(i, v) for i, v in enumerate(values)))
    parts.append(f'<polygon class="area" points="{poly}"/>')
    for i, p in enumerate(PILLARS):
        score = report["pillars"][p]["score"]
        x, y = point(i, values[i])
        parts.append(
            f'<circle class="dot" cx="{x:.1f}" cy="{y:.1f}" r="3.5">'
            f"<title>{_e(PILLAR_LABEL[p])}: {_e(_fmt(score))}</title></circle>"
        )
        lx, ly = point(i, 1.2)
        anchor = "middle" if abs(lx - cx) < 8 else ("start" if lx > cx else "end")
        parts.append(
            f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}">{_e(PILLAR_LABEL[p])}'
            f'<tspan class="val" x="{lx:.1f}" dy="16">{_e(_fmt(score))}</tspan></text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _bar(score: float | None) -> str:
    width = 0.0 if score is None else max(0.0, min(100.0, score))
    return (
        '<div class="bar"><svg viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true">'
        f'<rect class="fg" width="{width:g}" height="8"/></svg></div>'
    )


def _safe_href(url: str) -> str:
    link = _e(url)
    if url.startswith("https://"):
        return f'<a href="{link}" rel="noopener noreferrer">{link}</a>'
    return link


def _row(f: dict[str, Any]) -> str:
    evidence = "".join(
        f"<li><code>{_e(_loc(i))}</code> <code>{_e(i['excerpt'])}</code>"
        + (f" <span>{_e(i['note'])}</span>" if i.get("note") else "")
        + "</li>"
        for i in f["evidence"]
    )
    question = f"<p><strong>Question:</strong> {_e(f['question'])}</p>" if f.get("question") else ""
    refs = "".join(f"<li>{_safe_href(r)}</li>" for r in f["references"])
    return (
        f'<tr data-status="{_e(f["status"])}" data-severity="{_e(f["severity"])}" '
        f'data-pillar="{_e(f["pillar"])}">'
        f'<td data-sort="{_STATUS_ORDER[f["status"]]}"><span class="st {_e(f["status"])}">'
        f"{_STATUS_ICON[f['status']]} {_STATUS_LABEL[f['status']]}</span></td>"
        f'<td data-sort="{_SEV_RANK[f["severity"]]}"><span class="sev {_e(f["severity"])}">'
        f"{_e(f['severity'])}</span></td>"
        f'<td class="c-rule" data-sort="{_e(f["rule_id"])}"><code>{_e(f["rule_id"])}</code></td>'
        f'<td class="c-res" data-sort="{_e(f["resource"])}"><code>{_e(f["resource"])}</code></td>'
        f'<td class="c-pillar" data-sort="{_e(PILLAR_LABEL[f["pillar"]])}">'
        f"{_e(PILLAR_LABEL[f['pillar']])}</td>"
        f'<td class="c-find" data-sort="{_e(f["title"])}"><details>'
        f"<summary>{_e(f['title'])}</summary>"
        f'<div class="detail">{question}<p>{_e(f["rationale"])}</p>'
        f"<p><strong>Fix:</strong> {_e(f['remediation'])}</p>"
        f"<p><strong>Evidence</strong></p><ul>{evidence or '<li>none (open question)</li>'}</ul>"
        f"<p><strong>References</strong></p><ul>{refs}</ul></div></details></td></tr>"
    )


def _options(items: list[tuple[str, str]]) -> str:
    return "".join(f'<option value="{_e(v)}">{_e(label)}</option>' for v, label in items)


def _csp_hash(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def _grade_card(s: dict[str, Any]) -> str:
    grade = s["grade"]
    css = "NA" if grade == "N/A" else grade
    if grade == "N/A":
        note = "Grade withheld: not enough of the rules could be answered from evidence."
    else:
        note = "Graded on answered rules only; open questions lower coverage."
    return (
        f'<div class="card grade"><div class="letter {css}" aria-label="Grade {_e(grade)}">'
        f"{_e(grade)}</div><p><strong>{_e(_fmt(s['overall_score']))}</strong> / 100</p>"
        f"<p>Evidence coverage {s['coverage']:g}%</p><p>{_e(note)}</p></div>"
    )


def _pillar_list(report: dict[str, Any]) -> str:
    items = []
    for p in PILLARS:
        info = report["pillars"][p]
        counts = (
            f"{info['pass']} pass &middot; {info['fail']} fail &middot; "
            f"{info['open_question']} open"
        )
        items.append(
            f"<li><div class='row'><span>{_e(PILLAR_LABEL[p])}</span>"
            f"<span class='num'>{_e(_fmt(info['score']))}</span></div>{_bar(info['score'])}"
            f"<div class='meta'>coverage {info['coverage']:g}% &middot; {counts}</div></li>"
        )
    return f'<ul class="pillars">{"".join(items)}</ul>'


def _chips(s: dict[str, Any]) -> str:
    chips = [
        f"<span class='chip'><span class='sev {sev}'>{sev}</span> "
        f"{s['by_severity'][sev]} failing</span>"
        for sev in SEVERITIES
    ]
    c = s["counts"]
    chips += [
        f"<span class='chip'>{c['pass']} pass</span>",
        f"<span class='chip'>{c['fail']} fail</span>",
        f"<span class='chip'>{c['open_question']} open questions</span>",
    ]
    return f'<div class="chips" aria-label="Summary counts">{"".join(chips)}</div>'


def _filters() -> str:
    statuses = [("fail", "Fail"), ("open_question", "Open question"), ("pass", "Pass")]
    severities = [(v, v.capitalize()) for v in SEVERITIES]
    pillars = [(p, PILLAR_LABEL[p]) for p in PILLARS]

    def select(ident: str, label: str, items: list[tuple[str, str]]) -> str:
        return (
            f'<select id="{ident}" aria-label="{label}">'
            f'<option value="">All {label.lower()}</option>{_options(items)}</select>'
        )

    return (
        '<div class="tools" role="search"><input id="q" type="search" '
        'placeholder="Filter by rule, resource, text" aria-label="Filter findings">'
        + select("f-status", "Statuses", statuses)
        + select("f-sev", "Severities", severities)
        + select("f-pillar", "Pillars", pillars)
        + '</div><p class="meta" id="shown" aria-live="polite"></p>'
    )


def _table(head: list[str], rows: str, table_id: str = "") -> str:
    ident = f' id="{table_id}"' if table_id else ""
    cells = "".join(f'<th scope="col"><button type="button">{h}</button></th>' for h in head)
    return (
        f'<div class="tablewrap"><table{ident}><thead><tr>{cells}</tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
    )


def _inventory(report: dict[str, Any]) -> str:
    rows = "".join(
        f"<tr><td>{_e(i['kind'])}</td><td><code>{_e(i['path'])}</code></td><td>{i['items']}</td>"
        f"<td><code>{_e(i['sha256'])}</code></td></tr>"
        for i in report["evidence_inventory"]
    )
    plain = "".join(f'<th scope="col">{h}</th>' for h in ("Kind", "File", "Items", "sha256"))
    count = len(report["evidence_inventory"])
    return (
        f'<details class="inv"><summary>Evidence inventory ({count} files)</summary>'
        f'<div class="tablewrap"><table><thead><tr>{plain}</tr></thead>'
        f"<tbody>{rows}</tbody></table></div></details>"
    )


def scorecard_html(report: dict[str, Any]) -> str:
    """A single self-contained page: inline CSS/JS/SVG, no external requests (CSP enforces it)."""
    s = report["summary"]
    svc = report.get("service") or {}
    title = svc.get("name") or report["target"]
    tier = svc.get("tier")
    stamp = report.get("generated_at") or "deterministic run (no timestamp)"
    csp = (
        "default-src 'none'; img-src data:; base-uri 'none'; form-action 'none'; "
        f"style-src {_csp_hash(_CSS)}; script-src {_csp_hash(_JS)}"
    )
    heads = ["Status", "Severity", "Rule", "Resource", "Pillar", "Finding"]
    rows = "".join(_row(f) for f in sorted_findings(report))
    warnings = "".join(f"<li class='warn'>{_e(w)}</li>" for w in report.get("warnings", []))
    version = _e(report.get("tool", {}).get("version", ""))
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{_e(csp)}">'
        f"<title>Proving Ground scorecard: {_e(title)}</title>"
        f"<style>{_CSS}</style></head><body><main>"
        f"<h1>Proving Ground scorecard: {_e(title)}</h1>"
        f'<p class="sub">Target <code>{_e(report["target"])}</code> &middot; owner '
        f"{_e(svc.get('owner') or 'unknown')} &middot; tier "
        f"{_e(tier if tier is not None else 'unknown')} &middot; {_e(stamp)}</p>"
        f'<section class="grid" aria-label="Summary">{_grade_card(s)}'
        f'<div class="card"><h2>Pillars</h2>{_radar_svg(report)}</div>'
        f'<div class="card"><h2>Pillar scores</h2>{_pillar_list(report)}</div></section>'
        f"{_chips(s)}<h2>Findings</h2>{_filters()}{_table(heads, rows, 'findings')}"
        f"{_inventory(report)}"
        + (f"<h2>Warnings</h2><ul>{warnings}</ul>" if warnings else "")
        + f"<footer>Generated by pgctl {version}. No evidence, no claim: every verdict cites a "
        "file, line and hash. Scores come from deterministic code, not from a model.</footer>"
        f"</main><script>{_JS}</script></body></html>\n"
    )


def write_outputs(report: dict[str, Any], out_dir: str) -> list[str]:
    """Write the six deliverables into ``out_dir`` (created if needed); return their paths."""
    os.makedirs(out_dir, exist_ok=True)
    contents = {
        "report.json": json.dumps(report, indent=2, sort_keys=False) + "\n",
        "evidence-map.md": evidence_map_md(report),
        "evidence-map.csv": evidence_map_csv(report),
        "risks-and-gaps.md": risks_and_gaps_md(report),
        "open-questions.md": open_questions_md(report),
        "scorecard.html": scorecard_html(report),
    }
    written = []
    for name in OUTPUT_FILES:
        path = os.path.join(out_dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(contents[name])
        written.append(path)
    return written
