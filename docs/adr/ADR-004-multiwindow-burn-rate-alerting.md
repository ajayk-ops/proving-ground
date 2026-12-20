# ADR-004: Multiwindow, multi-burn-rate SLO alerting over static thresholds

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [slo-math.md](../slo-math.md), [shop-api SLO spec](../slo/shop-api-slo-spec.md), [slo-burn runbook](../runbooks/slo-burn.md)

## Context and problem statement

An SLO is only useful if something tells a human when it is in danger, and tells them neither too late nor too often. The common starting point is a static threshold on the symptom: "page if the 5xx rate is above 1% for 5 minutes."

Static thresholds fail in both directions, and the arithmetic is short enough to show. Take a 99.9% availability objective over 30 days. The error budget is 0.1% of requests, which is 43.2 minutes of full outage equivalent (0.001 x 30 x 24 x 60).

- **Misses the slow leak.** A steady 0.8% error ratio never crosses a 1% threshold, yet it is a burn rate of 0.008 / 0.001 = 8 and exhausts the whole 30-day budget in 30 / 8 = 3.75 days.
- **Pages on noise.** A five-minute blip at 2% crosses the threshold and pages, yet costs 0.02 x 5 = 0.1 minute-equivalents, which is 0.1 / 43.2 = 0.23% of the budget.

The alert should be a function of *budget consumption rate*, not of the instantaneous symptom.

## Decision drivers

- Detect fast burn quickly (minutes) and slow burn eventually, without paging for slow burn at 3 a.m.
- Stop alerting soon after recovery; do not leave an alert lingering for the length of its look-back window.
- Few knobs. Thresholds should derive from the objective, not be hand-tuned per service.
- Implementable as a pure function and as generated Prometheus rules, so it can be tested.

## Considered options

### Option 1: Static symptom thresholds

`error_ratio > X for Y minutes`.

- Good: trivially understood; easy to write.
- Bad: independent of the objective, so every service needs hand-tuning; blind to slow burn; noisy on blips (see arithmetic above).

### Option 2: Single-window burn-rate alert

Page if the burn rate over one window (for example 1 hour) exceeds a threshold.

- Good: threshold derives from the objective; catches both fast and slow burn if you pick windows well.
- Bad: one window cannot be both fast to detect and fast to reset. A long window detects reliably but keeps firing for up to the window length after recovery; a short window resets quickly but pages on blips.

### Option 3: Multiwindow, multi-burn-rate (chosen)

Each alert pairs a **long window** (is a meaningful amount of budget being spent?) with a **short window** (is it still happening right now?) and fires only when *both* exceed the burn threshold. Several (burn, window) tiers cover fast, medium and slow burn. This is the approach from the Google SRE Workbook, chapter 5, "Alerting on SLOs".

- Good: thresholds derive from the objective; fast burn pages in minutes; slow burn becomes a ticket; the short window makes the alert clear shortly after recovery.
- Bad: more rules to generate, more recording rules to maintain (windows of 5m, 30m, 1h, 2h, 6h, 1d and 3d), and the slow tiers need correspondingly long metric retention.
- Bad: low-traffic services are poorly served: with very few requests, a single failure produces an extreme burn rate. The Workbook discusses mitigations (synthetic traffic, grouping services, longer windows). Our demo uses a load generator for this reason.

### Option 4: Budget-exhaustion forecasting

Extrapolate current consumption to predict the time to exhaustion and alert when that falls below a threshold.

- Good: intuitive for humans ("budget gone in 6 hours").
- Bad: the extrapolation model (linear on which window?) becomes the hidden tuning parameter; forecasts are volatile at low volume; harder to test than a threshold.

## Decision outcome

Chosen: **Option 3**, with the policy fixed in `pgctl.slo.BURN_POLICY` so docs, generator and evaluator share one source:

| Severity | Burn rate | Long window | Short window | Budget consumed when it fires |
|---|---|---|---|---|
| page | 14.4 | 1h | 5m | 2% |
| page | 6 | 6h | 30m | 5% |
| ticket | 3 | 1d | 2h | 10% |
| ticket | 1 | 3d | 6h | 10% |

The relationships are checkable: *budget consumed = burn rate x long window / SLO window*, and *short window = long window / 12*.

| Check | Arithmetic over a 30-day (720 h) window |
|---|---|
| 14.4 x 1h | 14.4 / 720 = 2% |
| 6 x 6h | 36 / 720 = 5% |
| 3 x 24h | 72 / 720 = 10% |
| 1 x 72h | 72 / 720 = 10% |

Three of the four tiers are the Workbook's recommended settings; the 3x / 1d / 2h ticket tier follows the same construction and fills the gap between the 6x page and the 1x ticket.

**Worked behaviour for a 99.9% SLO** (budget ratio 0.001):

| Scenario | Burn | What fires, and when |
|---|---|---|
| Total outage (100% errors) | 1000 | The 1h long window reaches the 1.44% threshold after 0.0144 x 60 min = 0.864 min, about 52 seconds. The 5m window is already above threshold. Pages in roughly a minute plus evaluation delay. |
| 5% errors, sustained | 50 | The 1h window crosses 1.44% after 1.44 / 5 x 60 = 17.3 min. Pages. |
| 0.8% errors, sustained | 8 | Does not reach the 14.4 tier. The 6x tier fires once the 6h window averages above 0.6%: 0.6 / 0.8 x 6h = 4.5 h, by which point 5% of budget is spent. Pages. |
| 0.2% errors, sustained | 2 | Below 3x, so no 1d ticket. The 1x / 3d tier fires after 0.1 / 0.2 x 72h = 36 h, with 10% of budget spent. Ticket. |
| 2% blip for 5 minutes | 20 | The 5m window is hot but the 1h window averages 0.17%, below the 1.44% threshold: no page. Correct: the cost was 0.23% of budget. |
| Recovery after any incident | | The short window drops below threshold within its own length (5m for the top tier), so the alert clears quickly even though the long window is still elevated. |

### Consequences

- **Good:** One source of truth (`BURN_POLICY`) generates alerts, appears in docs and drives tests. Changing the policy is a reviewed code change, not a Prometheus edit.
- **Good:** Alert thresholds derive from the objective: a 99.0% objective gets the same policy with ten times the error-ratio thresholds, automatically.
- **Bad:** The generated rule file is larger than a hand-written alert. Reviewers read the policy table, not every rule.
- **Bad:** The policy assumes a 30-day rolling window and roughly steady traffic. It is a default, not a law. Services with different windows or traffic shapes need the parameters revisited.
- **Neutral:** Alerts say *how fast* budget is burning, not *why*. Diagnosis is the job of the [runbook](../runbooks/slo-burn.md).

## Validation

- `pgctl.slo.evaluate_alerts` is a pure function, so scenarios like those in the table above can be written as table-driven tests, with the observed error ratio per window as input and the set of firing alerts as output.
- The `OBS-*` rule family is where this decision should be checkable by the assessment itself: does a service's Prometheus rule file contain burn-rate alerts, or only static thresholds? See [rules.md](../rules.md) for what is implemented.

## References

- Google SRE Workbook, chapter 5, "Alerting on SLOs" (multiwindow, multi-burn-rate alerts and the low-traffic caveats).
