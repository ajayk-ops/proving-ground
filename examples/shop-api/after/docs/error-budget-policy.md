# shop-api error budget policy

Fictional policy for the fictional `shop-api` (owner: `team-checkout`, tier 1). It turns the SLOs in `service.yaml` into decisions.

| Budget state (30d window) | What happens |
|---|---|
| More than 50% remaining | Normal feature work. Chaos experiments may run in production during business hours. |
| 10% to 50% remaining | Reliability work is prioritised alongside features. New risky changes need a rollback plan in the PR. |
| Below 10% remaining | Feature releases pause except fixes for the burn. Only reliability work and security fixes ship. |
| Exhausted (0% or less) | Freeze until the 30d window recovers or the owner and the service's stakeholders sign an explicit exception, recorded in the postmortem. |

**Alerts map to the same policy.** A page (14.4x over 1h and 5m, or 6x over 6h and 30m) means the budget is being spent fast enough
to exhaust it within days: stop and investigate. A ticket (3x over 1d, 1x over 3d) means a slow leak: schedule the fix this sprint.

**Outages that consume more than 20% of the budget in one incident** get a blameless postmortem with owned, dated action items.

**Who decides:** the service owner role. The policy is reviewed quarterly, or after any incident that exhausts the budget.
