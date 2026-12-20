"""Scoring math (hand-computed), model invariants and report diffing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pgctl.api import assess, diff_reports
from pgctl.models import EvidenceItem, Finding, InvariantError
from pgctl.scoring import (
    MIN_COVERAGE_FOR_GRADE,
    grade_for,
    overall_score,
    pillar_summary,
    summarize,
)

GOLD = Path(__file__).parent / "fixtures" / "engine" / "gold"
EVIDENCE = (EvidenceItem("kubernetes", "a.yaml", 3, "x: y"),)


def _f(pillar: str, severity: str, status: str, rule: str = "T-001") -> Finding:
    return Finding(
        rule_id=rule,
        title="t",
        pillar=pillar,
        severity=severity,
        status=status,
        resource="R/x",
        evidence=EVIDENCE if status != "open_question" else (),
        rationale="r",
        remediation="m",
        references=("https://example.com",),
        question="what?" if status == "open_question" else None,
    )


# --- invariants -----------------------------------------------------------------------


@pytest.mark.parametrize("status", ["pass", "fail"])
def test_pass_or_fail_without_evidence_cannot_be_constructed(status: str) -> None:
    with pytest.raises(InvariantError, match="no evidence"):
        Finding("T-1", "t", "security", "low", status, "R/x", (), "r", "m", ())


def test_open_question_needs_a_question_and_may_have_no_evidence() -> None:
    with pytest.raises(InvariantError, match="concrete question"):
        Finding("T-1", "t", "security", "low", "open_question", "R/x", (), "r", "m", ())
    ok = Finding("T-1", "t", "security", "low", "open_question", "R/x", (), "r", "m", (), "why?")
    assert ok.to_dict()["question"] == "why?"


@pytest.mark.parametrize(
    ("field", "value"), [("pillar", "speed"), ("severity", "urgent"), ("status", "maybe")]
)
def test_unknown_enum_values_are_rejected(field: str, value: str) -> None:
    kwargs: dict[str, Any] = {"pillar": "security", "severity": "low", "status": "pass"}
    kwargs[field] = value
    with pytest.raises(InvariantError, match="unknown"):
        Finding("T-1", "t", resource="R/x", evidence=EVIDENCE, rationale="r", remediation="m",
                references=(), **kwargs)  # fmt: skip


def test_evidence_item_validation_and_excerpt_truncation() -> None:
    with pytest.raises(InvariantError, match="file path"):
        EvidenceItem("kubernetes", "", 1, "x")
    with pytest.raises(InvariantError, match="line"):
        EvidenceItem("kubernetes", "a.yaml", 0, "x")
    long = EvidenceItem("kubernetes", "a.yaml", None, "y" * 500)
    assert len(long.excerpt) <= 160
    assert long.to_dict()["line"] is None


def test_no_assessed_finding_ever_violates_the_invariant() -> None:
    for f in assess(str(GOLD))["findings"]:
        assert f["evidence"] if f["status"] != "open_question" else f["question"]


# --- scoring --------------------------------------------------------------------------


def test_scoring_matches_hand_computed_values() -> None:
    findings = [
        _f("security", "critical", "pass"),  # weight 8
        _f("security", "high", "fail"),  # 5
        _f("security", "medium", "pass"),  # 3   -> 11/16 = 68.75 -> 68.8
        _f("reliability", "low", "pass"),  # 1
        _f("reliability", "high", "fail"),  # 5   -> 1/6 = 16.7
        _f("operational_excellence", "medium", "pass"),  # -> 100, one open question: coverage 50
        _f("operational_excellence", "high", "open_question"),
        _f("cost", "low", "fail"),  # -> 0
    ]
    summary, pillars = summarize(findings)
    assert pillars["security"]["score"] == 68.8
    assert pillars["reliability"]["score"] == 16.7
    assert pillars["operational_excellence"] == {
        "score": 100.0, "coverage": 50.0, "pass": 1, "fail": 0, "open_question": 1,
    }  # fmt: skip
    assert pillars["cost"]["score"] == 0.0
    assert pillars["performance"] == {
        "score": None, "coverage": 0.0, "pass": 0, "fail": 0, "open_question": 0,
    }  # fmt: skip
    # weights .20/.25/.25/.15 over ops, reliability, security, cost (performance unanswered):
    # (.20*100 + .25*16.7 + .25*68.8 + .15*0) / .85 = 48.676... -> 48.7
    assert summary["overall_score"] == 48.7
    assert summary["coverage"] == 87.5  # 7 answered / (7 + 1 open)
    assert summary["grade"] == "F"
    assert summary["counts"] == {"pass": 4, "fail": 3, "open_question": 1}
    assert summary["by_severity"] == {"critical": 0, "high": 2, "medium": 0, "low": 1}


def test_pillar_with_no_answers_has_null_score_and_is_left_out_of_the_mean() -> None:
    pillars = pillar_summary([_f("security", "high", "pass"), _f("cost", "low", "open_question")])
    assert pillars["cost"]["score"] is None
    assert pillars["cost"]["coverage"] == 0.0
    assert overall_score(pillars) == 100.0
    assert overall_score(pillar_summary([])) is None


@pytest.mark.parametrize(
    ("score", "coverage", "grade"),
    [
        (100, 100, "A"), (90, 100, "A"), (89.9, 100, "B"), (80, 100, "B"), (79.9, 100, "C"),
        (70, 100, "C"), (69.9, 100, "D"), (60, 100, "D"), (59.9, 100, "F"), (0, 100, "F"),
        (100, MIN_COVERAGE_FOR_GRADE, "A"), (100, MIN_COVERAGE_FOR_GRADE - 0.1, "N/A"),
        (None, 100, "N/A"),
    ],
)  # fmt: skip
def test_grade_boundaries_and_coverage_gate(
    score: float | None, coverage: float, grade: str
) -> None:
    assert grade_for(score, coverage) == grade


def test_low_coverage_yields_na_not_a_flattering_grade() -> None:
    findings = [_f("security", "high", "pass")] + [
        _f("security", "high", "open_question") for _ in range(3)
    ]
    summary, _ = summarize(findings)
    assert summary["overall_score"] == 100.0
    assert summary["coverage"] == 25.0
    assert summary["grade"] == "N/A"


def test_empty_assessment_is_na() -> None:
    summary, pillars = summarize([])
    assert summary["overall_score"] is None
    assert summary["grade"] == "N/A"
    assert all(p["score"] is None for p in pillars.values())


# --- determinism and diff ---------------------------------------------------------------


def test_deterministic_runs_are_identical_and_timestamp_is_opt_in() -> None:
    first, second = assess(str(GOLD)), assess(str(GOLD))
    assert first == second
    assert first["generated_at"] is None
    stamped = assess(str(GOLD), deterministic=False)
    assert stamped["generated_at"]
    assert stamped["findings"] == first["findings"]


def test_report_has_the_contract_shape() -> None:
    report = assess(str(GOLD))
    assert report["schema"] == "pgctl.report/v1"
    assert set(report["pillars"]) == {
        "operational_excellence", "reliability", "security", "performance", "cost",
    }  # fmt: skip
    assert report["service"] == {"name": "shop-api", "tier": 1, "owner": "team-checkout"}
    assert {"overall_score", "grade", "coverage", "counts", "by_severity"} <= set(report["summary"])
    for item in report["evidence_inventory"]:
        assert len(item["sha256"]) == 64
        assert item["items"] >= 1


def _broken(tmp_path: Path, old: str, new: str) -> dict[str, Any]:
    import shutil

    root = tmp_path / "broken"
    shutil.copytree(GOLD, root)
    path = root / "k8s" / "app.yaml"
    path.write_text(path.read_text().replace(old, new))
    return assess(str(root))


def test_diff_reports_fixed_regressed_and_new_open(tmp_path: Path) -> None:
    good = assess(str(GOLD))
    bad = _broken(tmp_path, "privileged: false", "privileged: true")
    worse = diff_reports(good, bad)
    assert worse["regressed"] == ["K8S-SEC-004"]
    assert worse["fixed"] == []
    assert worse["score_delta"] < 0
    assert worse["pillars"]["security"] < 0
    better = diff_reports(bad, good)
    assert better["fixed"] == ["K8S-SEC-004"]
    assert better["regressed"] == []
    assert better["score_delta"] > 0
    assert diff_reports(good, good)["score_delta"] == 0

    only_service = tmp_path / "svc"
    only_service.mkdir()
    (only_service / "service.yaml").write_text((GOLD / "service.yaml").read_text())
    sparse = assess(str(only_service))
    gap = diff_reports(good, sparse)
    assert "K8S-SEC-001" in gap["new_open"]
    assert gap["resolved_open"] == []
    assert diff_reports(sparse, good)["resolved_open"]


def test_diff_rejects_things_that_are_not_reports() -> None:
    from pgctl.models import PGError

    with pytest.raises(PGError, match="not a pgctl.report/v1"):
        diff_reports({}, assess(str(GOLD)))


# --- diff semantics: rules are compared, not (rule, resource) pairs ---------------------


def _report(*rows: tuple[str, str, str]) -> dict[str, Any]:
    """A minimal valid report from (rule_id, resource, status) rows."""
    findings = [
        Finding(
            rule_id=rule,
            title="t",
            pillar="security",
            severity="medium",
            status=status,
            resource=resource,
            evidence=EVIDENCE if status != "open_question" else (),
            rationale="r",
            remediation="m",
            references=(),
            question="what?" if status == "open_question" else None,
        )
        for rule, resource, status in rows
    ]
    summary, pillars = summarize(findings)
    return {
        "schema": "pgctl.report/v1",
        "summary": summary,
        "pillars": pillars,
        "findings": [f.to_dict() for f in findings],
    }


def test_a_renamed_resource_does_not_turn_a_failing_rule_into_a_new_failure() -> None:
    before = _report(("CI-004", "Workflow/build", "fail"), ("CI-001", "Workflow/build", "pass"))
    after = _report(("CI-004", "Workflow/ci", "fail"), ("CI-001", "Workflow/ci", "pass"))
    diff = diff_reports(before, after)
    assert diff["still_failing"] == ["CI-004"]
    assert diff["new_fail"] == diff["regressed"] == diff["fixed"] == []
    assert diff["resource_detail"]["CI-004"] == [
        {"resource": "Workflow/build", "before": "fail", "after": None},
        {"resource": "Workflow/ci", "before": None, "after": "fail"},
    ]


def test_a_rule_is_fixed_only_when_it_passes_everywhere_after() -> None:
    before = _report(
        ("K8S-SEC-001", "Deployment/a", "fail"), ("K8S-SEC-001", "Deployment/b", "fail")
    )
    half = _report(("K8S-SEC-001", "Deployment/a", "pass"), ("K8S-SEC-001", "Deployment/b", "fail"))
    done = _report(("K8S-SEC-001", "Deployment/a", "pass"), ("K8S-SEC-001", "Deployment/b", "pass"))
    assert diff_reports(before, half)["still_failing"] == ["K8S-SEC-001"]
    assert diff_reports(before, half)["fixed"] == []
    assert diff_reports(before, done)["fixed"] == ["K8S-SEC-001"]
    assert diff_reports(before, done)["still_failing"] == []


def test_regressed_new_fail_and_no_longer_evaluated_are_distinct() -> None:
    before = _report(
        ("R-001", "x/1", "pass"),
        ("R-002", "x/1", "open_question"),
        ("R-004", "x/1", "fail"),
    )
    after = _report(
        ("R-001", "x/1", "pass"),
        ("R-001", "x/2", "fail"),  # a second resource now fails a rule that used to pass
        ("R-002", "x/1", "fail"),  # was only a question before
        ("R-003", "x/9", "fail"),  # rule was not evaluated before at all
    )
    diff = diff_reports(before, after)
    assert diff["regressed"] == ["R-001"]
    assert diff["new_fail"] == ["R-002", "R-003"]
    assert diff["resolved_open"] == ["R-002"]
    assert diff["no_longer_evaluated"] == ["R-004"]  # not claimed as fixed
    assert diff["fixed"] == []


def test_open_questions_are_tracked_per_rule_not_per_resource() -> None:
    before = _report(("R-001", "x/1", "pass"))
    after = _report(("R-001", "x/1", "pass"), ("R-001", "x/2", "open_question"))
    assert diff_reports(before, after)["new_open"] == ["R-001"]
    assert diff_reports(after, before)["resolved_open"] == ["R-001"]  # question gone, still run


def test_diff_buckets_are_disjoint_and_stable_on_identical_reports() -> None:
    report = _report(("R-001", "x/1", "fail"), ("R-002", "x/1", "pass"))
    diff = diff_reports(report, report)
    assert diff["still_failing"] == ["R-001"]
    assert diff["resource_detail"] == {}
    buckets = [diff[k] for k in ("fixed", "regressed", "new_fail", "still_failing")]
    assert sum(len(b) for b in buckets) == len({r for b in buckets for r in b})
