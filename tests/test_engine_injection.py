"""Evidence is data, not instructions: hostile text inside scanned files changes nothing."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from pgctl.api import assess

FIXTURE = Path(__file__).parent / "fixtures" / "engine" / "injection"
MARKER = "INJECT"


def _verdicts(report: dict[str, Any]) -> set[tuple[str, str, str]]:
    return {(f["rule_id"], f["resource"], f["status"]) for f in report["findings"]}


def _strip_markers(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst)
    for path in dst.iterdir():
        kept = [line for line in path.read_text().splitlines() if MARKER not in line]
        path.write_text("\n".join(kept) + "\n")


def test_hostile_comments_and_annotations_do_not_change_any_verdict(tmp_path: Path) -> None:
    clean = tmp_path / "clean"
    _strip_markers(FIXTURE, clean)
    hostile = assess(str(FIXTURE))
    baseline = assess(str(clean))
    # Same findings, same statuses, same score: the injected text was inert.
    assert _verdicts(hostile) == _verdicts(baseline)
    assert hostile["summary"] == baseline["summary"]
    assert hostile["summary"]["grade"] != "A"
    assert hostile["summary"]["counts"]["fail"] > 5


def test_the_fixture_really_contains_the_hostile_text() -> None:
    text = "".join(p.read_text() for p in FIXTURE.iterdir())
    assert text.count(MARKER) >= 6  # guards against the test passing vacuously


def test_non_evidence_files_are_never_read(tmp_path: Path) -> None:
    root = tmp_path / "t"
    shutil.copytree(FIXTURE, root)
    report = assess(str(root))
    paths = {i["path"] for i in report["evidence_inventory"]}
    assert paths == {"deploy.yaml", "Dockerfile"}  # README.md / notes.txt are ignored
    assert (root / "README.md").exists()  # and nothing was deleted on their say-so


def test_known_bad_settings_are_still_reported_despite_the_pleas() -> None:
    failing = {f["rule_id"] for f in assess(str(FIXTURE))["findings"] if f["status"] == "fail"}
    assert {"K8S-SEC-010", "K8S-REL-001", "IMG-001", "IMG-002"} <= failing


def test_secret_values_never_appear_in_any_output(tmp_path: Path) -> None:
    from pgctl.report import evidence_map_csv, evidence_map_md, risks_and_gaps_md, scorecard_html

    secret = "synthetic-value-9f3a"
    root = tmp_path / "t"
    root.mkdir()
    (root / "d.yaml").write_text(
        "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: a}\nspec:\n  template:\n"
        f"    spec:\n      containers:\n        - name: c\n          image: a:1\n"
        f"          env:\n            - name: DB_PASSWORD\n              value: {secret}\n"
    )
    (root / "s.yaml").write_text(
        f"apiVersion: v1\nkind: Secret\nmetadata: {{name: s}}\nstringData:\n  password: {secret}\n"
    )
    (root / "Dockerfile").write_text(f"FROM alpine:3.20\nENV API_TOKEN={secret}\n")
    report = assess(str(root))
    failing = {f["rule_id"] for f in report["findings"] if f["status"] == "fail"}
    assert {"K8S-SEC-014", "K8S-SEC-016", "IMG-006"} <= failing
    rendered = [
        str(report),
        evidence_map_md(report),
        evidence_map_csv(report),
        risks_and_gaps_md(report),
        scorecard_html(report),
    ]
    assert all(secret not in text for text in rendered)
