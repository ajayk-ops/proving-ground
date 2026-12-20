"""SLO math with hand-computed expectations (see docs/slo-math.md for the derivations)."""

from __future__ import annotations

import math

import pytest

from pgctl import slo

# ---------------------------------------------------------------- error budget


@pytest.mark.parametrize(
    ("objective", "days", "ratio", "minutes", "text"),
    [
        (99.9, 30, 0.001, 43.2, "43m 12s"),  # 0.001 * 30 * 1440
        (99.99, 30, 0.0001, 4.32, "4m 19s"),
        (99.0, 30, 0.01, 432.0, "7h 12m"),
        (99.9, 7, 0.001, 10.08, "10m 5s"),  # 0.001 * 7 * 1440 = 10.08 min = 604.8 s
        (99.5, 28, 0.005, 201.6, "3h 21m 36s"),
    ],
)
def test_error_budget_hand_computed(objective, days, ratio, minutes, text):
    budget = slo.error_budget(objective, days)
    assert budget["budget_ratio"] == pytest.approx(ratio, rel=1e-12)
    assert budget["budget_minutes"] == pytest.approx(minutes, rel=1e-12)
    assert budget["allowed_downtime_per_window"] == text


def test_error_budget_default_window_is_30_days():
    assert slo.error_budget(99.9) == slo.error_budget(99.9, 30)


def test_budget_ratio_is_exact_not_float_noise():
    # 1 - 99.9/100 in binary floats is 0.0010000000000000009; Decimal keeps it exact.
    assert slo.error_budget(99.9)["budget_ratio"] == 0.001


@pytest.mark.parametrize("bad", [0, 100, -1, 100.5, float("nan"), float("inf"), "99.9", None, True])
def test_objective_must_be_strictly_between_0_and_100(bad):
    with pytest.raises(ValueError, match="objective"):
        slo.error_budget(bad)


@pytest.mark.parametrize("bad", [0, -3, 1.5, True, "30"])
def test_window_days_must_be_positive_int(bad):
    with pytest.raises(ValueError, match="window_days"):
        slo.error_budget(99.9, bad)


# ------------------------------------------------------------------ burn rate


def test_burn_rate_hand_computed():
    assert slo.burn_rate(0.0144, 99.9) == pytest.approx(14.4)  # the page threshold
    assert slo.burn_rate(0.001, 99.9) == pytest.approx(1.0)  # exactly on budget
    assert slo.burn_rate(0.01, 99.9) == pytest.approx(10.0)
    assert slo.burn_rate(0.0, 99.9) == 0.0
    assert slo.burn_rate(1.0, 99.0) == pytest.approx(100.0)  # total outage vs 1% budget


def test_threshold_for_14_4x_on_99_9_is_1_44_percent():
    assert slo.error_ratio_threshold(14.4, 99.9) == 0.0144
    assert slo.error_ratio_threshold(6, 99.9) == 0.006
    assert slo.error_ratio_threshold(3, 99.9) == 0.003
    assert slo.error_ratio_threshold(1, 99.9) == 0.001


@pytest.mark.parametrize("bad", [-0.1, 1.01, float("nan"), "0.1", None])
def test_error_ratio_must_be_a_ratio(bad):
    with pytest.raises(ValueError, match="error_ratio"):
        slo.burn_rate(bad, 99.9)


def test_burn_rate_is_monotonic_in_error_ratio():
    ratios = [i / 2000 for i in range(0, 2001)]
    for objective in (90.0, 99.0, 99.9, 99.95, 99.99, 99.999):
        rates = [slo.burn_rate(r, objective) for r in ratios]
        assert all(a <= b for a, b in zip(rates, rates[1:], strict=False))
        assert rates[0] == 0.0


def test_stricter_objective_burns_faster_for_the_same_errors():
    objectives = [90.0, 99.0, 99.5, 99.9, 99.99]
    rates = [slo.burn_rate(0.002, o) for o in objectives]
    assert rates == sorted(rates)
    assert len(set(rates)) == len(rates)


@pytest.mark.parametrize("objective", [90.0, 99.0, 99.9, 99.95, 99.999])
@pytest.mark.parametrize("burn", [0.5, 1, 3, 6, 14.4, 100])
def test_threshold_and_burn_rate_are_inverses(objective, burn):
    ratio = slo.error_ratio_threshold(burn, objective)
    if ratio <= 1:
        assert slo.burn_rate(ratio, objective) == pytest.approx(burn)


def test_time_to_exhaustion():
    assert slo.time_to_exhaustion_minutes(1) == 43_200  # 30 days
    assert slo.time_to_exhaustion_minutes(14.4) == pytest.approx(3000)  # 50 hours
    assert slo.time_to_exhaustion_minutes(1, window_days=7) == 10_080
    with pytest.raises(ValueError, match="positive"):
        slo.time_to_exhaustion_minutes(0)


# ---------------------------------------------------------------- BURN_POLICY


@pytest.mark.parametrize("row", slo.BURN_POLICY, ids=lambda row: f"{row['burn']}x-{row['long']}")
def test_policy_budget_pct_matches_first_principles(row):
    """budget consumed = burn * window / period, for a 30-day period."""
    derived = slo.budget_consumed_pct(row["burn"], row["long"], 30)
    assert derived == pytest.approx(row["budget_consumed_pct"])


def test_policy_hand_computed_rows():
    assert slo.budget_consumed_pct(14.4, "1h") == pytest.approx(2.0)  # 14.4 * 1 / 720
    assert slo.budget_consumed_pct(6, "6h") == pytest.approx(5.0)  # 6 * 6 / 720
    assert slo.budget_consumed_pct(3, "1d") == pytest.approx(10.0)  # 3 * 24 / 720
    assert slo.budget_consumed_pct(1, "3d") == pytest.approx(10.0)  # 1 * 72 / 720


def test_policy_shape_matches_the_workbook():
    assert [(r["severity"], r["burn"], r["long"], r["short"]) for r in slo.BURN_POLICY] == [
        ("page", 14.4, "1h", "5m"),
        ("page", 6, "6h", "30m"),
        ("ticket", 3, "1d", "2h"),
        ("ticket", 1, "3d", "6h"),
    ]
    # Workbook guidance: the short window is 1/12 of the long window.
    for row in slo.BURN_POLICY:
        long_m, short_m = (slo.parse_duration_minutes(row[k]) for k in ("long", "short"))
        assert long_m == 12 * short_m


def test_known_windows_are_sorted_by_length():
    assert slo.known_windows() == ["5m", "30m", "1h", "2h", "6h", "1d", "3d"]


# ----------------------------------------------------------- duration parsing


@pytest.mark.parametrize(
    ("text", "minutes"),
    [("5m", 5), ("30m", 30), ("1h", 60), ("2h", 120), ("1d", 1440), ("3d", 4320), ("2w", 20_160)],
)
def test_parse_duration_minutes(text, minutes):
    assert slo.parse_duration_minutes(text) == minutes


@pytest.mark.parametrize("bad", ["", "0m", "5", "1.5h", "h", "5x", " 5m", "-5m", None, 5])
def test_parse_duration_rejects_garbage(bad):
    with pytest.raises(ValueError, match="invalid duration"):
        slo.parse_duration_minutes(bad)


def test_parse_window_days_requires_whole_days():
    assert slo.parse_window_days("30d") == 30
    assert slo.parse_window_days("4w") == 28
    with pytest.raises(ValueError, match="whole number of days"):
        slo.parse_window_days("36h")


@pytest.mark.parametrize(
    ("minutes", "text"),
    [
        (0, "0s"),
        (0.001, "<1s"),
        (1, "1m"),
        (43.2, "43m 12s"),
        (60, "1h"),
        (1440, "1d"),
        (1501.5, "1d 1h 1m 30s"),
    ],
)
def test_format_duration(minutes, text):
    assert slo.format_duration(minutes) == text


# ------------------------------------------------------------ cost of nines


@pytest.mark.parametrize(
    ("availability", "per_30d", "per_year"),
    [
        (99.0, "7h 12m", "3d 15h 36m"),
        (99.5, "3h 36m", "1d 19h 48m"),
        (99.9, "43m 12s", "8h 45m 36s"),
        (99.95, "21m 36s", "4h 22m 48s"),
        (99.99, "4m 19s", "52m 34s"),
        (99.999, "26s", "5m 15s"),
    ],
)
def test_nines_table_hand_computed(availability, per_30d, per_year):
    row = next(r for r in slo.nines_table() if r["availability_pct"] == availability)
    assert row["downtime_per_30d"] == per_30d
    assert row["downtime_per_year"] == per_year
    assert len(row["implication"]) > 40


def test_nines_table_downtime_strictly_decreases():
    minutes = [slo.downtime_minutes(r["availability_pct"], 365) for r in slo.nines_table()]
    assert minutes == sorted(minutes, reverse=True)
    assert len(set(minutes)) == len(minutes)


# ------------------------------------------------------------ evaluate_alerts

SLO_999 = {"objective": 99.9, "window": "30d"}


def _fired(error_ratios, slo_dict=SLO_999):
    return [(a["severity"], a["burn"]) for a in slo.evaluate_alerts(slo_dict, error_ratios)]


@pytest.mark.parametrize(
    ("observed", "expected"),
    [
        # Everything on fire: 2% errors on every window exceeds all four thresholds.
        (
            dict.fromkeys(slo.known_windows(), 0.02),
            [("page", 14.4), ("page", 6), ("ticket", 3), ("ticket", 1)],
        ),
        # 0.7% sustained: above 6x (0.6%), 3x (0.3%) and 1x (0.1%) but below 14.4x (1.44%).
        (dict.fromkeys(slo.known_windows(), 0.007), [("page", 6), ("ticket", 3), ("ticket", 1)]),
        # Slow leak at 0.2%: only the 1x ticket.
        (dict.fromkeys(slo.known_windows(), 0.002), [("ticket", 1)]),
        # Healthy.
        (dict.fromkeys(slo.known_windows(), 0.0), []),
        # Exactly on the threshold does not fire: the comparison is strict, like the PromQL.
        ({"1h": 0.0144, "5m": 0.0144}, []),
        ({"1h": 0.01441, "5m": 0.01441}, [("page", 14.4)]),
        # Long window high but the short window has recovered: the alert resets quickly.
        ({"1h": 0.05, "5m": 0.0}, []),
        # Short window spiking but the long window is not yet elevated: no page for a blip.
        ({"1h": 0.001, "5m": 0.9}, []),
        # A missing window is an absent series: that alert cannot fire.
        ({"1h": 0.5}, []),
        ({}, []),
    ],
)
def test_evaluate_alerts_table(observed, expected):
    assert _fired(observed) == expected


def test_evaluate_alerts_reports_context():
    (alert,) = slo.evaluate_alerts(SLO_999, {"1h": 0.02, "5m": 0.03})
    assert alert == {
        "severity": "page",
        "burn": 14.4,
        "long": "1h",
        "short": "5m",
        "threshold": 0.0144,
        "long_error_ratio": 0.02,
        "short_error_ratio": 0.03,
        "budget_consumed_pct": pytest.approx(2.0),
    }


def test_evaluate_alerts_budget_pct_follows_the_slo_window():
    (alert,) = slo.evaluate_alerts({"objective": 99.9, "window": "7d"}, {"1h": 0.02, "5m": 0.02})
    assert alert["budget_consumed_pct"] == pytest.approx(14.4 / (7 * 24) * 100)


def test_evaluate_alerts_scales_with_objective():
    # Same 0.5% errors: a 99% SLO is at 0.5x burn (quiet), a 99.9% SLO at 5x (ticketing).
    observed = dict.fromkeys(slo.known_windows(), 0.005)
    assert _fired(observed, {"objective": 99.0}) == []
    assert _fired(observed, {"objective": 99.9}) == [("ticket", 3), ("ticket", 1)]


@pytest.mark.parametrize(
    ("slo_dict", "observed", "match"),
    [
        ({"objective": 99.9}, {"10m": 0.1}, "unknown window"),
        ({}, {"1h": 0.1}, "objective"),
        ({"objective": 99.9}, {"1h": 2}, "error_ratios"),
        ("not a dict", {}, "objective"),
        ({"objective": 100}, {}, "objective"),
    ],
)
def test_evaluate_alerts_validates_input(slo_dict, observed, match):
    with pytest.raises(ValueError, match=match):
        slo.evaluate_alerts(slo_dict, observed)


# ------------------------------------------------------------------- simulate


def test_simulate_two_percent_errors_for_thirty_minutes():
    result = slo.simulate(99.9, 0.02, 30)
    assert result["burn_rate"] == pytest.approx(20.0)
    # 20x for 30 min of a 43,200-minute period = 20 * 30 / 43200 = 1.3889% of the budget.
    assert result["budget_consumed_pct"] == pytest.approx(20 * 30 / 43_200 * 100)
    first = {(a["burn"], a["long"]): a["first_fire_minutes"] for a in result["alerts"]}
    # first fire = threshold * long_window / error_ratio
    assert first[(14.4, "1h")] == pytest.approx(0.0144 * 60 / 0.02)  # 43.2 minutes
    assert first[(6, "6h")] == pytest.approx(0.006 * 360 / 0.02)  # 108 minutes
    assert first[(3, "1d")] == pytest.approx(0.003 * 1440 / 0.02)  # 216 minutes
    assert first[(1, "3d")] == pytest.approx(0.001 * 4320 / 0.02)  # 216 minutes
    assert not any(a["fires_within_duration"] for a in result["alerts"])


def test_simulate_marks_alerts_that_fire_within_the_duration():
    result = slo.simulate(99.9, 0.02, 60)
    fired = [a["burn"] for a in result["alerts"] if a["fires_within_duration"]]
    assert fired == [14.4]


def test_simulate_orders_alerts_by_first_fire_time():
    times = [a["first_fire_minutes"] for a in slo.simulate(99.9, 0.5, 10)["alerts"]]
    assert times == sorted(times)


def test_simulate_two_percent_budget_in_one_hour_at_14_4x():
    # The defining property of the 14.4x row: one hour of it burns 2% of a 30-day budget.
    result = slo.simulate(99.9, 0.0144, 60)
    assert result["budget_consumed_pct"] == pytest.approx(2.0)


def test_simulate_quiet_below_the_slowest_threshold():
    # 1x is the lowest threshold and the comparison is strict, so exactly-on-budget stays quiet.
    assert slo.simulate(99.9, 0.001, 600)["alerts"] == []
    assert slo.simulate(99.9, 0.0, 600)["alerts"] == []


@pytest.mark.parametrize("bad", [0, -5, 1.5, True, "30"])
def test_simulate_validates_duration(bad):
    with pytest.raises(ValueError, match="duration_minutes"):
        slo.simulate(99.9, 0.02, bad)


@pytest.mark.parametrize("error_ratio", [0.002, 0.007, 0.02, 0.2, 1.0])
@pytest.mark.parametrize("row", slo.BURN_POLICY, ids=lambda row: f"{row['burn']}x")
def test_closed_form_first_fire_matches_minute_by_minute_simulation(row, error_ratio):
    """Cross-check the closed form against an explicit sliding-window average, per minute."""
    threshold = slo.error_ratio_threshold(row["burn"], 99.9)
    long_m, short_m = (
        slo.parse_duration_minutes(row["long"]),
        slo.parse_duration_minutes(row["short"]),
    )
    closed = slo.first_fire_minutes(99.9, error_ratio, row)
    brute = None
    for minute in range(1, long_m + 2):
        long_avg = error_ratio * min(minute, long_m) / long_m
        short_avg = error_ratio * min(minute, short_m) / short_m
        if long_avg > threshold and short_avg > threshold:
            brute = minute
            break
    if closed is None:
        assert brute is None
    else:
        assert brute is not None
        assert math.floor(closed) + 1 == brute or math.isclose(closed, brute, abs_tol=1e-9)


@pytest.mark.parametrize("error_ratio", [0.002, 0.007, 0.02, 0.2, 1.0])
@pytest.mark.parametrize("row", slo.BURN_POLICY, ids=lambda row: f"{row['burn']}x")
def test_an_alert_fires_exactly_when_its_budget_fraction_has_been_spent(row, error_ratio):
    """First-principles identity: consumed at first fire = burn_threshold * long / period.

    Independent of how bad the outage is, a 14.4x/1h page always trips after 2% of the budget
    is gone, a 6x/6h page after 5%, and so on - which is why the table lists those percentages.
    """
    fires_at = slo.first_fire_minutes(99.9, error_ratio, row)
    if fires_at is None:  # at or below the threshold: the alert can never fire
        assert error_ratio <= slo.error_ratio_threshold(row["burn"], 99.9)
        return
    consumed_at_fire = slo.burn_rate(error_ratio, 99.9) * fires_at / 43_200 * 100
    assert consumed_at_fire == pytest.approx(row["budget_consumed_pct"])
