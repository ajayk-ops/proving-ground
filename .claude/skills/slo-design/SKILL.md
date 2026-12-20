---
name: slo-design
description: "Design SLIs, SLOs, error budgets and multiwindow multi-burn-rate alerts for a service, then generate Prometheus rules with `pgctl slo`. Use when defining or reviewing service-level objectives, writing alert rules, computing downtime budgets, or checking that alerts match the declared objective."
when_to_use: "Triggers include \"define SLOs\", \"error budget\", \"burn rate\", \"alerting for\", \"99.9 means how many minutes\", \"page vs ticket\"."
argument-hint: "<service.yaml>"
allowed-tools: Read Grep Glob Write Edit Bash(pgctl *)
---

# SLO design

An SLO is a promise you can measure and a budget you can spend. Work from the user journey, then to the
metric, never the reverse.

## Steps
1. **Pick critical user journeys** (checkout, login, search). 1-3 per service. Reject "CPU < 80%": that is a
   cause, not an experience.
2. **Choose SLIs as a ratio of good to valid events** (see [references/sli-catalog.md](references/sli-catalog.md)):
   availability, latency (fraction below a threshold), correctness/freshness as applicable. Define "valid"
   explicitly (exclude health checks, 4xx caused by clients).
3. **Set objectives from evidence and cost, not aspiration.** Ask: what does the dependency chain allow?
   A service cannot exceed the product of its hard dependencies' availability. Use
   `pgctl slo budget --objective 99.9 --window 30d` for minutes of allowed unreliability. Never do the
   arithmetic by hand in a report.
4. **Write it in `service.yaml`** under `spec.slos[]` (name, objective, window, `sli.errorRatio` with the
   `{window}` placeholder, `runbook`). Run `pgctl assess` on it: `SVC-*` rules check completeness.
5. **Generate alerts**: `pgctl slo gen service.yaml --out infra/observability/slo-rules.yaml`
   (or the project's `make slo-gen`). Policy is the SRE Workbook ch. 5 multiwindow, multi-burn-rate set:

   | Severity | Burn | Long | Short | Budget consumed |
   |---|---|---|---|---|
   | page | 14.4 | 1h | 5m | 2% |
   | page | 6 | 6h | 30m | 5% |
   | ticket | 3 | 1d | 2h | 10% |
   | ticket | 1 | 3d | 6h | 10% |

6. **Check the alerts are testable**: `pgctl slo simulate --objective 99.9 --error-ratio 0.02 --duration 30m`
   shows which alerts fire and when for a constant outage. Record at least one "must fire" and one
   "must not fire" case; `pgctl slo burn` converts an observed error ratio to a burn rate.
7. **Write the error-budget policy** (what happens at 0% budget): see the template in
   [references/error-budget-policy.md](references/error-budget-policy.md). A budget without a consequence is decoration.

## Review checklist
- [ ] Every SLO has an owner, a window, a runbook link, and both a page and a ticket path.
- [ ] Latency SLO is a *threshold ratio*, not an average or a p99 gauge.
- [ ] Objective is achievable given critical dependencies (state the arithmetic source).
- [ ] Short-window condition is present on every page alert (prevents alerts that stay red after recovery).
- [ ] Alert labels route to the right team; annotations link the runbook.
- [ ] Low-traffic services: note that ratio SLIs are noisy; prefer longer windows or synthetic probes.
- [ ] No SLO claims in docs that the metrics do not back.

## Do not
Invent numbers for traffic or error rates; promise nines you have no measurement for; "fix" a flapping
alert by deleting the short window.
