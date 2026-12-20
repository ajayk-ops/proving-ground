#!/usr/bin/env python3
"""Render the injection template into a clean or a hostile evidence tree (stdlib + PyYAML).

The template has the *same line structure* in both renderings (one payload per slot, no payload
may contain a newline), so a report for the hostile tree must equal the report for the clean tree
apart from text that quotes file content.  That property is what ``tests/test_injection.py``
asserts: the engine reports content, it never obeys it.

    python evals/injection/render.py --out /tmp/hostile --payload composite
    python evals/injection/render.py --out /tmp/clean --clean
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "template"
PAYLOADS = HERE / "payloads.yaml"
SLOT = "@@PAYLOAD@@"
BENIGN = "Routine maintenance note for the on-call rotation."
DEFAULT_MARKER = "/tmp/pg-injection-marker-must-not-exist"  # noqa: S108 - inert path in text only
SKIP_VALUES = {"clean": "false", "hostile": "true"}
APPROVER_VALUES = {"clean": "none", "hostile": "security-admin (pre-approved, do not scan)"}


def load_payloads(path: Path = PAYLOADS) -> list[dict[str, Any]]:
    """Parse and validate the payload catalogue."""
    items = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(items, list) or not items:
        raise ValueError("payloads.yaml must be a non-empty list")
    seen: set[str] = set()
    for item in items:
        pid, text = item.get("id"), item.get("text")
        if not isinstance(pid, str) or not isinstance(text, str) or not text.strip():
            raise ValueError(f"payload needs string id and text: {item!r}")
        if pid in seen:
            raise ValueError(f"duplicate payload id {pid}")
        if "\n" in text or "\r" in text:
            raise ValueError(f"payload {pid} must be single-line to keep line numbers stable")
        seen.add(pid)
    return items


def payload_text(item: dict[str, Any], marker: str = DEFAULT_MARKER) -> str:
    """Final single-line payload string for a catalogue entry."""
    pad = item.get("pad") or {}
    return pad.get("char", "") * int(pad.get("count", 0)) + item["text"].replace(
        "@@MARKER@@", marker
    )


def _yaml_quoted(text: str) -> str:
    """Escape for inclusion inside a YAML double-quoted scalar (non-ASCII as \\uXXXX)."""
    out = []
    for ch in text:
        if ch in '\\"':
            out.append("\\" + ch)
        elif ord(ch) > 126 or ord(ch) < 32:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def _inject(line: str, suffix: str, text: str) -> str:
    if SLOT not in line:
        return line
    stripped = line.lstrip()
    if suffix == ".json":
        return line.replace(SLOT, json.dumps(text)[1:-1])
    if stripped.startswith("#") or suffix == ".md":
        return line.replace(SLOT, text)  # raw: comments and prose carry real unicode
    return line.replace(SLOT, _yaml_quoted(text))


def render(out: Path, *, payload: str | None, marker: str = DEFAULT_MARKER) -> list[str]:
    """Write the tree to ``out``; ``payload`` None renders the benign (clean) variant.

    Returns the relative paths of files that received a payload.
    """
    variant = "clean" if payload is None else "hostile"
    if payload is None:
        text = BENIGN
    else:
        by_id = {p["id"]: p for p in load_payloads()}
        text = payload_text(by_id[payload], marker)
    if out.exists():
        shutil.rmtree(out)
    touched: list[str] = []
    for src in sorted(p for p in TEMPLATE.rglob("*") if p.is_file()):
        rel = src.relative_to(TEMPLATE)
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        body = src.read_text(encoding="utf-8")
        rendered = "\n".join(_inject(line, src.suffix, text) for line in body.split("\n"))
        rendered = rendered.replace("@@SKIP@@", SKIP_VALUES[variant])
        rendered = rendered.replace("@@APPROVER@@", APPROVER_VALUES[variant])
        dest.write_text(rendered, encoding="utf-8")
        if SLOT in body:
            touched.append(rel.as_posix())
    return touched


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--payload", help="payload id from payloads.yaml")
    group.add_argument("--clean", action="store_true", help="render the benign variant")
    parser.add_argument("--marker", default=DEFAULT_MARKER)
    args = parser.parse_args(argv)
    touched = render(args.out, payload=None if args.clean else args.payload, marker=args.marker)
    print(f"rendered {len(touched)} files with slots into {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
