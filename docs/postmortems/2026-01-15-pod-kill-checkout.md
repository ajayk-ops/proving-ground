# Postmortem: pod-kill experiment on shop-api checkout (hypothesis refuted)

> **Synthetic exercise: fictional data, produced from `infra/chaos/results/example-pod-kill.json`.** No real system, user or incident is described. `shop-api` and `example-corp` are fictional. The numbers come from that file; every derived figure below can be recomputed by hand.

| Field | Value |
|---|---|
| Date | 2026-01-15 (UTC) |
| Experiment | `pod-kill-checkout` |
| Service | `shop-api`, tier 1, owner role `team-checkout` |
| Environment | Demo cluster with synthetic load (no real users) |
| Outcome | `hypothesis_refuted` |
| Severity | Exercise. No customer impact. Findings rated as for production. |
| Status | Final, with action items open |
| Format | No individual attribution: people appear only as roles, and factors are system conditions |

## Summary

We killed one of the three `shop-api` pods every 30 seconds for three minutes (`SIGKILL`, grace period 0) while synthetic load ran. The hypothesis was that the availability error ratio would stay below 0.1% over the experiment window.

Redundancy did its job: the two surviving pods stayed Ready, and each replacement was Ready about 12 seconds after its predecessor was killed. But every kill left a short burst of failed requests, because requests already routed to the dead pod fail until endpoint removal propagates. Averaged over the window the error ratio was **0.31%**, three times the threshold, with a peak one-minute ratio of **0.42%**. The hypothesis is refuted.

The cost in error budget was tiny: **about 0.022% of the monthly availability budget**. No SLO alert fired, which is what the alert policy is designed to do. The finding is not about budget. It is that a crash, as opposed to a graceful rollout, produces a small but guaranteed error burst per pod loss for callers that do not retry, and that burst is invisible in the dashboards as a separate signal.

## Experiment

| Element | Value |
|---|---|
| Hypothesis | Killing 1 of 3 `shop-api` pods every 30 s keeps the availability error ratio below 0.1% over the experiment window |
| Steady state | Availability error ratio below 0.1% (budget ratio of the 99.9% objective), confirmed before injection |
| Injection | Kill 1 of 3 `shop-api` pods every 30 s (`SIGKILL`, grace period 0) for 3 minutes: six pods killed |
| Why `SIGKILL` | It models a crash. The application's graceful-drain logic on `SIGTERM` is deliberately not exercised |
| Abort condition | One-minute error ratio above 0.05 (5%, fifty times the budget ratio). Armed before start. Never approached: the highest one-minute ratio was 0.0042 |
| Blast radius | At most one of three pods at a time, `shop` namespace only |
| Window | 14:02:00 to 14:05:00 UTC injection, with a cooldown observation at 14:06:00 |

## Impact

No customers were affected. Impact is expressed against the production SLO so the finding can be sized.

| Measure | Value |
|---|---|
| Peak one-minute error ratio | **0.42%** (0.0042), at the first kill |
| Error ratio over the 3-minute window | **0.31%** (0.0031), which is 3.1 times the 0.1% threshold |
| Duration of impact | **3 minutes** (the injection window) |
| Burn rate over the window | **3.1x** (0.0031 / 0.001); peak 4.2x |
| Budget consumed (availability SLO, 99.9% over 30 days) | **0.0215%**, recorded as 0.022% |

### Error budget arithmetic

Budget for a 99.9% objective over 30 days:

- Window: 30 x 24 x 60 = 43,200 minutes. Budget ratio: 1 - 0.999 = 0.001.
- Budget in time: 43,200 x 0.001 = **43.2 minutes** (2,592 seconds) of full-outage equivalent.

Consumed, calculated two independent ways and compared with the result file (all assume traffic spread evenly over the month, the same assumption the result file states):

| Method | Calculation | Result |
|---|---|---|
| Time equivalent | 0.0031 x 3 min = 0.0093 min of full outage (0.56 s); 0.0093 / 43.2 | 0.0215% |
| Burn rate x duration / window | 3.1 x 3 min / 43,200 min = 3.1 x 0.0000694 | 0.0215% |
| Result file | `slo_budget_consumed_pct` | 0.022% (0.0215% rounded) |

Upper bound, if the *peak* one-minute ratio had held for the whole window: 0.0042 x 3 / 43.2 = 0.0292%. The truth lies between 0.0215% and 0.0292%; both are far below any threshold in the [error budget policy](../slo/shop-api-slo-spec.md#5-error-budget-policy): the 20% single-incident postmortem trigger is 8.64 minutes, and the 50% caution line is 21.6 minutes.

**Sizing the pattern.** At 0.0215% per event, the budget could absorb more than 4,000 such events (100 / 0.0215 = about 4,650) before running out. Budget is not the constraint here. By budget alone this would not merit a postmortem. It is reviewed because a refuted hypothesis is always reviewed, and because the cause is deterministic: every pod crash costs a burst.

## Timeline (UTC)

All times 2026-01-15. Observations are taken from the experiment result.

| Time | Event |
|---|---|
| 14:01:00 | Steady state confirmed: availability error ratio 0.0 |
| 14:02:00 | Fault injected (`SIGKILL` pod kill every 30 s). Abort condition armed at a one-minute ratio of 0.05 |
| 14:02:30 | First pod killed. One-minute error ratio **0.0042** (the peak). Steady-state threshold of 0.001 exceeded |
| 14:02:42 | Replacement pod Ready; 3 of 3 pods serving. About 12 s from kill to Ready |
| 14:02:42 to 14:04:30 | Four further kills follow. Each is followed by a short burst of failures and a replacement that is Ready in about 12 s |
| 14:04:30 | Sixth pod killed. One-minute error ratio 0.0035 |
| 14:05:00 | Fault removed after 180 s. Experiment window ends |
| 14:06:00 | After cooldown, the 60-second availability error ratio is 0.0 |

## Detection

**How it was detected.** By the experiment's own steady-state probe, which compared the one-minute error ratio against the threshold during the run. At 14:02:30 it read 0.0042, more than four times the 0.001 budget ratio.

**Would production alerting have detected it? No, and by design.** The alert policy ([ADR-004](../adr/ADR-004-multiwindow-burn-rate-alerting.md)) pages on *sustained* budget burn: each alert needs both a long and a short window above its burn threshold. The table applies the policy to this event, assuming the only errors in each window are this event's (average ratio 0.31% for 3 minutes, so a window of length W holds 0.0031 x 3 / W).

| Tier | Long window: burn | Short window: burn | Burn needed in both | Fires |
|---|---|---|---|---|
| page, 14.4x (1h / 5m) | 0.155 | 1.86 | 14.4 | No |
| page, 6x (6h / 30m) | 0.026 | 0.31 | 6 | No |
| ticket, 3x (1d / 2h) | 0.0065 | 0.078 | 3 | No |
| ticket, 1x (3d / 6h) | 0.0022 | 0.026 | 1 | No |

Worked example for the top tier: the 1-hour window holds 3 minutes of 0.31% errors, so its ratio is 0.0031 x 3 / 60 = 0.000155 (0.0155%), a burn of 0.155; the 5-minute window gives 0.0031 x 3 / 5 = 0.00186, a burn of 1.86. Neither is near 14.4. The highest burn on any window was the 3.1x measured across the injection window itself, which is below every page threshold. That is the policy working as intended: three minutes at 3x should not wake anyone.

The converse is the lesson. **Silence from alerting is not evidence of an absence of impact.** Callers did see failures. See AI-2 and AI-3.

## Contributing factors

Conditions in the system, not decisions of people.

1. **Endpoint removal is not instantaneous.** After an abrupt kill, requests already routed to the dead pod fail until endpoint removal propagates. Each kill therefore produces a short, predictable burst of failures. Redundancy protected the *service* (two pods stayed Ready) but not the individual requests that were in flight to the lost pod.
2. **`SIGKILL` bypasses graceful drain.** The application's `SIGTERM` handler, which drains in-flight work during rollouts, cannot help in the crash case. A drain protects deploys and evictions; it does nothing for a process that is killed outright.
3. **No retry on connection resets for the checkout write.** The order write is idempotent on its cart identifier, so retrying a reset connection is safe, but neither the caller nor the ingress retried. Each reset surfaced as a failed request.
4. **Crash-induced errors are not separable.** Connection resets from a lost pod and application 5xx share one error ratio. Nothing on the dashboards distinguishes "a pod died" from "the application is returning errors".
5. **The SLO does not state an expected burst.** The objective has no explicit allowance for the error burst that a node or pod loss normally causes, so each such event is an unplanned cost rather than a budgeted one.
6. **Alerting is insensitive to short bursts, by design.** This is a strength for on-call health and a blind spot for this failure class.

## What went well

- **Redundancy held.** The two surviving pods stayed Ready throughout, and the replacement was Ready about 12 seconds after each kill. The zone spread kept the replacement on a different node.
- **Bounded blast radius and an armed abort.** At most one of three pods was disrupted at a time, in one namespace, and the abort condition (a one-minute ratio of 5%) was set before the run. The worst observed ratio was 0.42%, so the margin to abort was large.
- **Steady state was verified first and after.** A confirmed baseline (error ratio 0.0) and a cooldown reading of 0.0 bracket the run, so the effect is attributable to the injection.
- **The alert policy stayed quiet.** A three-minute event that costs 0.022% of the budget did not page anyone.
- **The result was recorded as structured data**, with timestamps and numbers, so this document could be written from it rather than from memory.

## What went wrong

- **The hypothesis was refuted.** The window error ratio was 0.31% against a 0.1% threshold. The system as built does not tolerate abrupt pod loss within its own objective if the loss recurs every 30 seconds.
- **Every kill had a user-visible cost.** Callers saw failed checkout writes that a safe retry would have absorbed.
- **The failure class had no signal of its own**, so it would be hard to tell from a real application error during an incident.
- **The hypothesis text assumed more protection than the mechanism provides.** The experiment definition credits readiness gating, replica spread and a disruption budget with keeping two pods serving. A disruption budget governs evictions, not a direct kill, so it contributes nothing to this particular result.

## Where we got lucky

- **Replacements were fast relative to the kill interval.** A replacement was Ready in about 12 seconds against a 30-second kill cadence. If readiness took longer than 30 seconds, kills would overlap, two of three pods would be unavailable at once, and the failure would no longer be a small burst. Headroom of a factor of 2.5 is not a design guarantee; it was a property of this run.
- **Load was steady and synthetic.** The budget figure assumes even traffic. The same burst at a peak hour would cost a larger share of the monthly budget.
- **No other fault coincided.** A deploy, a dependency slowdown or a node drain during the window would have compounded the effect and confused the attribution.

## Action items

| ID | Type | Summary | Owner (role) | Due | Priority |
|---|---|---|---|---|---|
| AI-1 | mitigate | Retry connection-reset failures at the caller or ingress for the checkout write; the order write is idempotent on its cart identifier, so retrying is safe | platform-team | 2026-02-01 | P1 |
| AI-2 | detect | Add a per-pod panel for connection resets so crash-induced errors are visible separately from application 5xx | sre-team | 2026-02-15 | P2 |
| AI-3 | process | Decide whether the availability SLO should explicitly budget for the expected error burst per node loss, and re-run this experiment after the retry change lands | service-owner | 2026-03-01 | P2 |

Success criterion for the re-run in AI-3: the same experiment, unchanged, finishes with an availability error ratio below 0.1% over the window. Retrying resets on an idempotent write is expected to move the caller-visible ratio there; the application-side connection resets will remain, which is why AI-2 exists.

## Lessons learned

1. **Redundancy protects capacity, not in-flight requests.** Three replicas keep the service up through a pod loss; they do not save the requests that were already on the lost pod. Only retries, hedging or idempotent design do.
2. **Name the failure you are modelling.** A graceful rollout and a crash are different failures with different mitigations. A drain fixes the first and cannot touch the second. The experiment chose the crash on purpose, and its result is only meaningful in that frame.
3. **Know what each control covers.** A disruption budget guards evictions, not direct deletion. Readiness gating guards traffic admission, not requests already routed. List what each control does *not* cover next to what it does.
4. **Do not triage by budget alone.** 0.022% of a budget is trivial; a deterministic, repeatable user-visible failure is not. Size the pattern as well as the event.
5. **Alerting and experiments cover different ground.** Burn-rate alerts are tuned not to wake people for brief events. Pre-production fault injection is how brief, repeatable events get found and fixed.
6. **Do the arithmetic both ways.** The budget consumed here was derived from the error ratio and the duration, and the burn rate and the window gave the same answer. If a stated budget cannot be reproduced from the ratio and the time, one of the inputs is wrong.

## Source data and reproduction

- Source: `infra/chaos/results/example-pod-kill.json` (`"synthetic": true`). The fields used here are the experiment ID, start and end times, injection description, observations, outcome, impact, findings and follow-ups.
- Run the experiment against the local demo with `make e2e` (needs Docker, kind and kubectl). A real run produces different numbers; this document is a worked example of the format and reasoning, not a record of a run.
- Draft a postmortem from a result file with `pgctl postmortem new`, and check blameless language, required sections and action-item owners and dates with `pgctl postmortem lint` (see `pgctl postmortem --help` for arguments).
