# SLO math: from error budget to burn-rate alerts

This page derives every number in `pgctl slo` from first principles, so you can check the
generator instead of trusting it. The code is `src/pgctl/slo.py`; each formula below has a test in
`tests/test_slo*.py` with the arithmetic written out by hand.

The alerting policy is the one in the Google SRE Workbook, chapter 5, **"Alerting on SLOs"**
(section "Multiwindow, Multi-Burn-Rate Alerts"). The decision to use it is recorded in
[ADR-004](adr/ADR-004-multiwindow-burn-rate-alerting.md); what to do when one fires is in the
[SLO burn runbook](runbooks/slo-burn.md).

## 1. Definitions

| Symbol | Meaning | Example |
|---|---|---|
| `O` | SLO objective, percent | 99.9 |
| `b = 1 - O/100` | error budget ratio: the fraction of events allowed to fail | 0.001 |
| `P` | SLO period | 30 d = 43,200 min |
| `e(W)` | observed error ratio averaged over a window `W` | 0.02 |

**Error budget in time.** If traffic is uniform, a budget of `b` equals `b * P` minutes of total
outage per period. For 99.9% over 30 days that is `0.001 * 43,200 = 43.2` minutes
(`pgctl slo budget --objective 99.9 --window 30d` prints `43m 12s`).

**Burn rate.** `B = e / b`: how many times faster than "exactly on budget" the budget is being
spent. `B = 1` exhausts the budget at the end of the period and not before. At `B = 10` it lasts
`P / B` = 3 days.

## 2. Deriving the thresholds

Burn at rate `B` for a window `W`. The errors produced are `e * W = B * b * W`, and the whole
period's budget is `b * P`, so:

```
budget fraction consumed  =  B * W / P
```

That is the only identity the policy needs. Alerting designers pick *how much budget they are
willing to lose before a human hears about it* (`f`) and the window `W` over which they want to
notice; the burn-rate threshold follows:

```
B = f * P / W            error-ratio threshold = B * b
```

| Severity | Burn `B` | Long window | Short window | Budget consumed `f` | Derivation (`P` = 720 h) |
|---|---|---|---|---|---|
| page | 14.4 | 1 h | 5 m | 2% | `0.02 * 720 / 1`   = 14.4 |
| page | 6 | 6 h | 30 m | 5% | `0.05 * 720 / 6`   = 6 |
| ticket | 3 | 1 d | 2 h | 10% | `0.10 * 720 / 24`  = 3 |
| ticket | 1 | 3 d | 6 h | 10% | `0.10 * 720 / 72`  = 1 |

The table is `pgctl.slo.BURN_POLICY`; a test re-derives the percentage column from
`budget_consumed_pct(burn, window)` so the constants cannot drift from the formula. The first,
second and fourth rows are the Workbook's Table 5-8; the 3x / 1 d / 2 h ticket row is the one in
the chapter's Prometheus example configuration. The short window is 1/12 of the long window, the
Workbook's guideline (also asserted in a test).

**What a threshold means as an error ratio.** `threshold = B * b`:

| Objective | Budget `b` | 14.4x (page) | 6x (page) | 3x (ticket) | 1x (ticket) |
|---|---|---|---|---|---|
| 99.0% | 1% | 14.4% | 6% | 3% | 1% |
| 99.9% | 0.1% | **1.44%** | 0.6% | 0.3% | 0.1% |
| 99.99% | 0.01% | 0.144% | 0.06% | 0.03% | 0.01% |

**Time to exhaustion if the burn is sustained** (`P / B`): 14.4x -> 2 d 2 h, 6x -> 5 d, 3x -> 10 d,
1x -> 30 d. This is why the first two page (someone must act before tomorrow) and the last two
only open tickets.

**A useful corollary.** For a constant error ratio `e` that starts from a clean window, an alert
trips when the long-window average crosses its threshold `T = B_thr * b`, i.e. at

```
t_fire = T * W_long / e
```

and the budget spent by then is `(e / b) * t_fire / P = B_thr * W_long / P = f`. An alert fires
at the moment its budget fraction `f` has been spent, no matter how severe the outage is; severity
only changes how soon that moment arrives. The tests check this identity for every row.

## 3. Why two windows

A single long-window alert has good *precision* (it only fires after real budget is gone) but a
terrible *reset time*: after an outage ends, the window keeps averaging the bad minutes for as long
as the window is long. Take the 14.4x page (1 h window, threshold 1.44%) and a 10-minute total
outage. The window average is `10/60 = 16.7%` and stays above 1.44% until the outage ages out of
the window, so the alert keeps firing for about `60 - 0.0144 * 60 = 59` minutes after recovery.

Adding a short window that must **also** exceed the threshold fixes that without giving up
precision. With a 5-minute short window the same alert clears about `5 - 0.0144 * 5 = 4.9` minutes
after the errors stop, because the short window empties quickly. The long window still guarantees
that a page means "a meaningful share of budget has gone", and the short window guarantees "and it
is still happening".

| Design | Detects fast burn | Precision (ignores blips) | Resets quickly | Cost |
|---|---|---|---|---|
| Static threshold, 5 min | yes | no: a 5-minute blip at 2% spends only 0.23% of the budget yet pages | yes | cheap, but blind to slow leaks |
| Long window only | yes | yes | no: ~59 min lag in the example | one rule per tier |
| Short window only | yes | no | yes | one rule per tier |
| **Long AND short (this policy)** | yes | yes | yes, about the short window | two windows per tier |

Costs to be honest about: seven recording rules per SLO (`5m 30m 1h 2h 6h 1d 3d`), long-range
`rate(...[3d])` queries, and metric retention of at least three days. Low-traffic services are
poorly served because a single failed request is an enormous burn rate; the Workbook discusses
mitigations.

## 4. Worked examples

All outputs below were produced by the commands shown.

**A. The page threshold.** 99.9% over 30 days, 14.4x: threshold `14.4 * 0.001 = 0.0144`, i.e.
1.44% errors. One hour of that spends `14.4 * 1 / 720 = 2%` of the budget.

```
$ pgctl slo burn --error-ratio 0.01 --objective 99.9
Error ratio:  1%  (objective 99.9%)
Burn rate:    10x
Budget gone:  3d if sustained (30d window)
...
  page    14.4x over 1h/5m  threshold    1.44%  now below
  page       6x over 6h/30m threshold     0.6%  now above
```

**B. A 2% error burst.** Objective 99.9%, 2% errors for 30 minutes from a clean start:

```
$ pgctl slo simulate --objective 99.9 --error-ratio 0.02 --duration 30m
Burn rate:             20x
Budget consumed:       1.39% of the 30d budget
Would fire if the outage continued:
  page   14.4x over 1h/5m  first fires at +43m 12s
  page   6x over 6h/30m  first fires at +1h 48m
  ticket 3x over 1d/2h  first fires at +3h 36m
  ticket 1x over 3d/6h  first fires at +3h 36m
```

Check by hand: burn `0.02 / 0.001 = 20`; consumed `20 * 30 / 43,200 = 1.39%`; first page at
`0.0144 * 60 / 0.02 = 43.2` minutes. Nothing has paged after 30 minutes even though more than 1% of
the month's budget is gone: the 14.4x page is defined to wait for 2%. If that is too slow for your
service, the lever is the objective or the policy, not the alert logic.

**C. The slow leak that static thresholds miss.** A steady 0.8% error ratio against 99.9% is a burn
of 8: the budget lasts `30 / 8 = 3 d 18 h`. The 14.4x page never fires (0.8% is below 1.44%), but the
6x page fires at `0.006 * 360 / 0.008 = 270` minutes (4 h 30 m), exactly when `8 * 4.5 / 720 = 5%` of
the budget has been spent.

**D. Total outage.** At 100% errors the 14.4x page needs `0.0144 * 60 = 0.86` minutes of long-window
average: it fires after about 52 seconds, and the 6x page after 2 m 10 s.

**E. A different period.** The burn-rate thresholds do not depend on the period; the budget
percentages do. For a 7-day SLO the 14.4x/1h row spends `14.4 / 168 = 8.57%` of the budget per
hour, so the generated description annotation says 8.57%. The period must be at least as long as
the longest alert window (3 d); `generate_rules` rejects shorter ones.

## 5. The generated rules

`pgctl slo gen service.yaml` emits, per SLO, one group containing:

- seven recording rules `slo:sli_error:ratio_rate<window>` with labels `service` and `slo`, built by
  substituting `{window}` in `sli.errorRatio`;
- four alerts `SLOBurnRate1h|6h|1d|3d` whose expression is

  ```
  slo:sli_error:ratio_rate1h{service="shop-api",slo="availability"} > (14.4 * 0.001)
  and
  slo:sli_error:ratio_rate5m{service="shop-api",slo="availability"} > (14.4 * 0.001)
  ```

  with `severity`, `service`, `slo`, `burn_rate`, window labels, `summary`/`description`
  annotations and `runbook_url` from the SLO's `runbook`.

Recording rules are listed before alerts in the same group because a group evaluates its rules in
order: alerts then read this cycle's samples rather than the previous cycle's. The factorised
threshold `(14.4 * 0.001)` is kept in the expression so a reviewer can see the derivation.

Alert evaluation is strict (`>`): a window sitting exactly on its threshold does not fire. Python
computes with `Decimal` so `14.4 * 0.001` is exactly `0.0144`, not `0.014400000000000001`.

## 6. Cost of nines

`pgctl slo nines` (year = 365 days):

| Availability | Per 30 days | Per year | What it implies |
|---|---|---|---|
| 99% | 7h 12m | 3d 15h 36m | Manual recovery and business-hours support suffice |
| 99.5% | 3h 36m | 1d 19h 48m | Needs real alerting; slow rollbacks still tolerable |
| 99.9% | 43m 12s | 8h 45m 36s | Burn-rate alerting, on-call, rollbacks in minutes |
| 99.95% | 21m 36s | 4h 22m 48s | No single point of failure; zone redundancy; error-budget release policy |
| 99.99% | 4m 19s | 52m 34s | Humans cannot respond in time: automated remediation and rollback |
| 99.999% | 26s | 5m 15s | Automatic, continuously tested failover; every hard dependency redundant |

Serial hard dependencies multiply: a service with three dependencies at 99.9% each cannot exceed
`0.999^3 = 99.7%` without redundancy or graceful degradation.

## 7. Assumptions and limits

- **Uniform traffic.** "Minutes of outage" and "fraction of requests" coincide only when traffic is
  steady. The simulator assumes it; real diurnal traffic burns budget faster at peak.
- **Constant error ratio from a clean start.** `simulate` models errors beginning at `t = 0` after a
  healthy window. In PromQL a window's ratio is normalised by the traffic actually present, which
  agrees with the model once the window is full of data. `first_fire_minutes` is the instant the
  window average crosses the threshold; Prometheus notices at its next evaluation tick (group
  interval 1 m).
- **Availability-style SLIs.** Anything expressible as `bad / total` works (latency SLIs count
  "too slow" as bad). Ratio-of-ratios and low-volume SLIs need care.
- **No `for:` clause.** The Workbook's example omits it; the short window already provides the
  debounce.

## Verification

Run on 2026-12-19, Python 3.13 (suite also run on 3.11):

- Unit tests with the hand-computed values above, property tests (monotonic burn rate, threshold /
  burn-rate inverse, closed-form first-fire time versus a minute-by-minute sliding-window
  simulation, "alert fires when its fraction is spent"), YAML round trip and rule-file structure
  checks: pass.
- `promtool check rules` on the generated file for two SLOs: `SUCCESS: 22 rules found`
  (promtool 2.45.3, taken from the Ubuntu `prometheus` package).
- `promtool test rules` with synthetic counters: no alert before errors; the 1 h and 6 h pages
  fire during a 5% error burst; ten minutes after the burst the 1 h page has reset while the 6 h
  page, whose short window is longer, still fires. A negative control (expecting the 1 h alert
  still firing) fails as it should.
- Not exercised: other promtool or Prometheus versions, a live Prometheus scraping a live service,
  Alertmanager routing of the `severity` labels.

The promtool tests in `tests/test_slo_promtool.py` skip, rather than pass, when promtool is absent.

## References

- Beyer, Murphy, Rensin, Kawahara, Thorne (eds.), *The Site Reliability Workbook*, O'Reilly 2018,
  chapter 5, "Alerting on SLOs" - <https://sre.google/workbook/alerting-on-slos/> (parameters table
  and Prometheus example read on 2026-12-19).
- Beyer, Jones, Petoff, Murphy (eds.), *Site Reliability Engineering*, O'Reilly 2016, chapter 3,
  "Embracing Risk" (error budgets) and chapter 4, "Service Level Objectives".
