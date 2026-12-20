# Postmortem: pod-kill-checkout on shop-api

> Blameless review: it examines systems, processes and decisions, never individuals.
> Synthetic example generated from a fictional experiment result.

**Status:** draft | **Service:** shop-api | **Experiment:** pod-kill-checkout

## Summary

Chaos experiment 'pod-kill-checkout' ran against 'shop-api' from 2026-01-15T14:02:00Z to 2026-01-15T14:12:00Z UTC (10 minutes); the hypothesis was refuted. Injected fault: kill 1 of 3 shop-api pods every 30s for 5m. Hypothesis: Killing one of three shop-api pods every 30s for 5m keeps the availability error ratio below 0.1%.

## Impact

- **SLO error budget consumed:** 1.8% (availability)
- **Peak error ratio:** 0.4%
- **Customer-visible duration:** 3 minutes
- **Steady-state definition:** error ratio &lt; 0.1% over 5m

## Timeline (UTC)

| Time (UTC) | Event |
| --- | --- |
| 2026-01-15T14:02:00Z | Experiment started: kill 1 of 3 shop-api pods every 30s for 5m |
| 2026-01-15T14:02:30Z | first pod killed |
| 2026-01-15T14:03:10Z | checkout error ratio rose above 0.1% |
| 2026-01-15T14:04:00Z | HighErrorRatio alert fired |
| 2026-01-15T14:07:00Z | fault injection stopped |
| 2026-01-15T14:09:30Z | error ratio back below 0.1% |
| 2026-01-15T14:12:00Z | Experiment ended (hypothesis refuted) |

## Detection

The first detection signal was 'HighErrorRatio alert fired' at 2026-01-15T14:04:00Z, 120 seconds after the experiment started.

## Contributing factors

- The readiness probe admitted traffic to restarted pods before the orders-db connection pool was warm.
- No PodDisruptionBudget limited how many pods could be disrupted at once.

## What went well

- The experiment was time-boxed: customer-visible impact lasted 3 minutes and spent 1.8% of the SLO error budget.
- A detection signal appeared 120 seconds in.

## What went wrong

- Peak error ratio 0.4% exceeded the steady-state threshold of 0.1%.
- The steady-state hypothesis was refuted by the injected fault.

## Where we got lucky

- Nothing recorded. The experiment result cannot show what limited impact by chance; add items during review.

## Action items

| ID | Type | Owner (role) | Due | Priority | Summary |
| --- | --- | --- | --- | --- | --- |
| AI-1 | prevent | platform-team | 2026-02-01 | P1 | Add a PodDisruptionBudget (minAvailable 2) for shop-api |
| AI-2 | detect | sre-team | 2026-02-15 | P2 | Alert on connection-pool saturation before the error ratio rises |
| AI-3 | process | checkout-team | 2026-02-22 | P2 | Re-run pod-kill-checkout after AI-1 and AI-2 and attach the result |

## Lessons learned

- The resilience claim did not hold under 'kill 1 of 3 shop-api pods every 30s for 5m'; treat it as unproven until the action items below are done and the experiment is re-run.
- Verify AI-1, AI-2, AI-3 by re-running experiment 'pod-kill-checkout' and recording the result.
