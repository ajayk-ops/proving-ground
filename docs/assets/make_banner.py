"""Regenerate docs/assets/banner.svg from real assessment results.

The radar on the banner is not decoration: it plots the actual pillar scores that
`pgctl assess` produces for examples/shop-api/{before,after}. Run after changing rules:

    python docs/assets/make_banner.py && rsvg-convert -w 1280 -h 640 docs/assets/banner.svg -o docs/assets/social-preview.png
"""

import math
from pathlib import Path

from pgctl.api import assess

ROOT = Path(__file__).resolve().parents[2]
ORDER = ["reliability", "security", "operational_excellence", "cost", "performance"]


def pillar_vector(variant: str) -> list[float]:
    base = ROOT / "examples" / "shop-api" / variant
    report = assess(str(base), service_file=str(base / "service.yaml"))
    return [max(0.0, (report["pillars"][p]["score"] or 0.0)) / 100 for p in ORDER]


W, H = 1280, 640
cx, cy, R = 1040, 215, 100
labels = ["Reliability", "Security", "Operational\nExcellence", "Cost", "Performance"]


def pt(k, r):
    a = math.radians(-90 + 72 * k)
    return cx + r * math.cos(a), cy + r * math.sin(a)


def poly(vals, fill, stroke, op):
    pts = " ".join("{:.1f},{:.1f}".format(*pt(k, R * v)) for k, v in enumerate(vals))
    return f'<polygon points="{pts}" fill="{fill}" fill-opacity="{op}" stroke="{stroke}" stroke-width="2.5" stroke-linejoin="round"/>'


rings = "".join(
    f'<polygon points="{" ".join("{:.1f},{:.1f}".format(*pt(k, R * s)) for k in range(5))}" fill="none" stroke="#243049" stroke-width="1"/>'
    for s in (0.25, 0.5, 0.75, 1)
)
axes = "".join(
    f'<line x1="{cx}" y1="{cy}" x2="{pt(k, R)[0]:.1f}" y2="{pt(k, R)[1]:.1f}" stroke="#243049" stroke-width="1"/>'
    for k in range(5)
)
lab = ""
for k, t in enumerate(labels):
    x, y = pt(k, R + 26)
    anc = "middle" if k == 0 else ("start" if x > cx else "end")
    lines = t.split("\n")
    for i, line in enumerate(lines):
        lab += f'<text x="{x:.1f}" y="{y + i * 15 + 4:.1f}" text-anchor="{anc}" font-size="13" fill="#7c8aa5">{line}</text>'
steps = ["Declare", "Assess", "Attack", "Measure", "Learn", "Gate"]
chips = ""
cw, gap, x0, y0 = 160, 32, 80, 430
for i, s in enumerate(steps):
    x = x0 + i * (cw + gap)
    hl = s in ("Assess", "Gate")
    chips += f'<rect x="{x}" y="{y0}" width="{cw}" height="58" rx="12" fill="{"#0f2a2e" if hl else "#111a30"}" stroke="{"#2dd4bf" if hl else "#2b3a5c"}" stroke-width="1.5"/>'
    chips += f'<text x="{x + cw / 2}" y="{y0 + 36}" text-anchor="middle" font-size="22" font-weight="600" fill="{"#5eead4" if hl else "#e2e8f0"}">{s}</text>'
    if i < 5:
        ax = x + cw + 6
        chips += f'<path d="M{ax} {y0 + 29} h{gap - 14} m-7 -6 l7 6 l-7 6" fill="none" stroke="#4b5d85" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="Proving Ground: Don't claim resilience. Prove it.">
<title>Proving Ground: Don't claim resilience. Prove it.</title>
<defs>
<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0a0f1f"/><stop offset="1" stop-color="#0d1630"/></linearGradient>
<pattern id="grid" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M40 0H0V40" fill="none" stroke="#131c33" stroke-width="1"/></pattern>
<linearGradient id="acc" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#2dd4bf"/><stop offset="1" stop-color="#60a5fa"/></linearGradient>
</defs>
<g font-family="Inter, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif">
<rect width="{W}" height="{H}" fill="url(#bg)"/><rect width="{W}" height="{H}" fill="url(#grid)"/>
<text x="80" y="238" font-size="78" font-weight="800" fill="#f8fafc" letter-spacing="1">PROVING GROUND</text>
<rect x="80" y="262" width="260" height="6" rx="3" fill="url(#acc)"/>
<text x="80" y="326" font-size="38" fill="#cbd5e1">Don't claim resilience. <tspan fill="#5eead4" font-weight="700">Prove it.</tspan></text>
<text x="80" y="376" font-size="22" fill="#94a3b8">Evidence-grounded SRE · DevSecOps · SLOs · Chaos · Claude agent guardrails</text>
{rings}{axes}
{poly(pillar_vector("before"), "#ef4444", "#f87171", 0.18)}
{poly(pillar_vector("after"), "#2dd4bf", "#5eead4", 0.22)}
{lab}
<circle cx="{cx - 95}" cy="{cy + 168}" r="5" fill="#f87171"/><text x="{cx - 84}" y="{cy + 173}" font-size="13" fill="#94a3b8">before</text>
<circle cx="{cx - 20}" cy="{cy + 168}" r="5" fill="#5eead4"/><text x="{cx - 9}" y="{cy + 173}" font-size="13" fill="#94a3b8">after</text>
{chips}
<text x="80" y="570" font-size="20" fill="#7c8aa5">Deterministic core · LLM at the edges · No evidence, no claim</text>
<text x="1200" y="570" text-anchor="end" font-size="20" font-weight="600" fill="#5eead4">pgctl</text>
</g></svg>'''
(ROOT / "docs" / "assets" / "banner.svg").write_text(svg, encoding="utf-8")
