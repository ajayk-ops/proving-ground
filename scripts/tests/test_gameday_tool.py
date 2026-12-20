"""gameday_tool: PromQL templating, result building and the budget arithmetic."""

from __future__ import annotations

import json
import math
from pathlib import Path

import gameday_tool as gt
import pytest

REPO = Path(__file__).resolve().parents[2]
AFTER = REPO / "examples" / "shop-api" / "after"
SERVICE = str(AFTER / "service.yaml")
EXPERIMENTS = sorted((REPO / "infra" / "chaos" / "experiments").glob("*.yaml"))


def test_burn_rate_alert_thresholds_imply_the_documented_budget_share() -> None:
    # SRE Workbook ch.5: 14.4x for 1h of a 30d window burns 2% of the budget; 6x for 6h burns 5%.
    month = 30 * 86_400
    assert gt.budget_consumed_pct(14.4 * 0.001, 0.001, 3600, month) == pytest.approx(2.0, abs=0.001)
    assert gt.budget_consumed_pct(6 * 0.001, 0.001, 6 * 3600, month) == pytest.approx(
        5.0, abs=0.001
    )
    assert gt.budget_consumed_pct(3 * 0.001, 0.001, 86_400, month) == pytest.approx(10.0, abs=0.001)


def test_budget_consumed_handles_no_data_and_zero_budget() -> None:
    assert gt.budget_consumed_pct(math.nan, 0.001, 60, 100) == 0.0
    assert gt.budget_consumed_pct(0.5, 0.0, 60, 100) == 0.0


def test_query_substitutes_the_window_into_the_slo_expression() -> None:
    q = gt.sli_query(SERVICE, "availability", "180s")
    assert "[180s]" in q
    assert "{window}" not in q
    assert 'code=~"5.."' in q


@pytest.mark.parametrize("bad", ["5", "1x", "60s; drop", "", "-5m", "5 m"])
def test_query_rejects_malformed_windows(bad: str) -> None:
    with pytest.raises(ValueError, match="bad duration"):
        gt.sli_query(SERVICE, "availability", bad)


def test_unknown_slo_is_an_error() -> None:
    with pytest.raises(KeyError):
        gt.sli_query(SERVICE, "nope", "60s")


def test_error_budget_ratio_from_objective() -> None:
    assert gt.error_budget_ratio(SERVICE, "availability") == pytest.approx(0.001)
    assert gt.error_budget_ratio(SERVICE, "latency") == pytest.approx(0.01)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ('{"status":"success","data":{"result":[{"value":[1,"0.25"]}]}}', 0.25),
        ('{"status":"success","data":{"result":[]}}', None),
        ('{"status":"error"}', None),
        ("not json", None),
        ('{"status":"success","data":{"result":[{"value":[1,"NaN"]}]}}', None),
    ],
)
def test_parse_scalar(payload: str, expected: float | None) -> None:
    value = gt.parse_scalar(payload)
    if expected is None:
        assert math.isnan(value)
    else:
        assert value == expected


@pytest.mark.parametrize(
    ("experiment", "required"),
    [(p.stem, p) for p in EXPERIMENTS if p.stem != "workflow-gameday"],
)
def test_every_experiment_manifest_is_complete_and_references_a_real_slo(
    experiment: str, required: Path
) -> None:
    meta = gt.annotations(str(required))
    for key in (
        "experiment", "hypothesis", "slo", "steady-state", "max-error-ratio",
        "abort-error-ratio", "injected", "default-duration-seconds",
    ):  # fmt: skip
        assert meta.get(key), f"{experiment}: missing annotation {key}"
    assert gt.slo_entry(SERVICE, meta["slo"])
    # Abort must be looser than the hypothesis, or the run aborts before it can conclude.
    assert float(meta["abort-error-ratio"]) > float(meta["max-error-ratio"])


def _result(**over):
    meta = gt.annotations(str(REPO / "infra/chaos/experiments/pod-kill.yaml"))
    args = {
        "meta": meta,
        "service": "shop-api",
        "slo": gt.slo_entry(SERVICE, "availability"),
        "started": "2026-01-15T14:02:00Z",
        "ended": "2026-01-15T14:05:00Z",
        "duration_s": 180.0,
        "window_error_ratio": 0.0005,
        "peak_error_ratio": 0.002,
        "aborted": False,
        "observations": [{"time": "2026-01-15T14:02:30Z", "event": "first pod killed"}],
    }
    args.update(over)
    return gt.build_result(**args)


def test_result_matches_the_contract_shape() -> None:
    r = _result()
    assert r["synthetic"] is False
    assert r["outcome"] == "hypothesis_confirmed"
    assert set(r["impact"]) == {"peak_error_ratio", "duration_minutes", "slo_budget_consumed_pct"}
    assert r["impact"]["duration_minutes"] == 3.0
    json.dumps(r)  # serialisable


@pytest.mark.parametrize(
    ("ratio", "aborted", "outcome", "has_followup"),
    [
        (0.001, False, "hypothesis_confirmed", False),  # exactly at the threshold still confirms
        (0.0011, False, "hypothesis_refuted", True),
        (math.nan, False, "hypothesis_refuted", True),  # no data is never a pass
        (0.0, True, "aborted", True),
    ],
)
def test_outcome_logic(ratio: float, aborted: bool, outcome: str, has_followup: bool) -> None:
    r = _result(window_error_ratio=ratio, aborted=aborted)
    assert r["outcome"] == outcome
    assert bool(r["follow_ups"]) is has_followup


def test_followup_due_date_is_two_weeks_after_start() -> None:
    r = _result(window_error_ratio=0.5)
    assert r["follow_ups"][0]["due"] == "2026-01-29"
