# shop-api SLO specification

> Fictional service of a fictional organization (`example-corp`). The numbers are illustrative but internally consistent, and every figure below was recomputed from first principles.

| Field | Value |
|---|---|
| Service | `shop-api` (checkout API) |
| Owner | `team-checkout` (role, not a person) |
| Tier | 1 (see [DR tiering](../dr/tiering.md)) |
| Recovery targets | RPO 15 min, RTO 60 min (from `service.yaml`) |
| Status | Active |
| Last reviewed | 2026-12-19 |
| Next review | monthly burn review; full SLO review every quarter |
| Machine-readable form | `slos:` block of `service.yaml` (schema `provingground.dev/v1`), consumed by `pgctl slo` to generate Prometheus rules |

This document is the human contract behind the `slos:` block. If they ever disagree, the disagreement is a bug: fix one of them in the same pull request.

---

## 1. User journeys

SLOs are written for what users experience, not for what components emit. Three journeys matter; the first dominates revenue.

| ID | Journey | Operations | Criticality | What the user sees when it fails |
|---|---|---|---|---|
| CUJ-1 | **Submit checkout** | `POST` order creation, payment authorisation hand-off | Critical | The purchase does not complete. Revenue is lost or deferred, and users may retry, which risks duplicate orders unless the operation is idempotent. |
| CUJ-2 | **View order status** | `GET` an order by ID | Important | Users cannot confirm that a purchase happened, and support contacts rise. |
| CUJ-3 | **Maintain cart** | Create cart, add and remove items | Important | Friction before purchase. Often tolerated for short periods. |

**Honest simplification.** The demo service exports `http_requests_total` and `http_request_duration_seconds` labelled by `service` and `code`. With those labels the SLIs below are **service-wide**. A per-journey SLO needs a route or handler label on the metrics, which is the correct target state: a healthy catalogue endpoint can hide a failing checkout inside a service-wide ratio. Until that label exists, CUJ-1 is protected by the service-wide SLO being strict enough to notice, plus the chaos experiments that target checkout specifically.

---

## 2. Service level indicators

An SLI is a ratio: **good events divided by valid events**, measured where the user can be affected, expressed here as an *error ratio* (bad over valid) so it plugs directly into burn-rate math.

### 2.1 Availability SLI

- **Valid events:** all HTTP requests handled by `shop-api` (`http_requests_total{service="shop-api"}`).
- **Bad events:** responses with status code `5xx`.
- **Not bad:** `4xx`. A client error is the client's problem by definition; but a sudden rise in `401`, `403` or `429` is a signal worth a dashboard, because a bad deploy can break authentication and show up only there.
- **Measurement point:** the service's own metrics endpoint.

```promql
# error ratio over {window}; the SLO generator substitutes 5m, 30m, 1h, 2h, 6h, 1d, 3d
sum(rate(http_requests_total{service="shop-api",code=~"5.."}[{window}]))
/
sum(rate(http_requests_total{service="shop-api"}[{window}]))
```

### 2.2 Latency SLI

- **Valid events:** all HTTP requests handled by `shop-api`.
- **Bad events:** requests slower than **500 ms** (the threshold is a product decision recorded here, not a technical constant; the demo service's default histogram buckets include 0.5 s on purpose so this SLI can be evaluated exactly).
- **Instrumentation requirement:** the histogram must expose a bucket boundary exactly at the threshold, `le="0.5"`. A quantile estimated from buckets (`histogram_quantile`) is a good dashboard but a poor SLI, because interpolation hides the actual proportion over the threshold.

```promql
1 - (
  sum(rate(http_request_duration_seconds_bucket{service="shop-api",le="0.5"}[{window}]))
  /
  sum(rate(http_request_duration_seconds_count{service="shop-api"}[{window}]))
)
```

### 2.3 Where this SLI is blind

A server-side SLI cannot see failures that never reach the service: DNS errors, an expired TLS certificate, a failing load balancer, a blocked network path. In those cases `shop-api` may look perfectly healthy while users see total failure. The complement is a black-box probe from outside the cluster (see the [certificate expiry runbook](../runbooks/certificate-expiry.md)). Tracking that probe as a *separate* indicator is future work in the demo; the gap is recorded here so it is not forgotten.

---

## 3. Objectives and error budgets

| SLO | SLI | Objective | Window | Error budget (ratio) | Allowed bad time per window |
|---|---|---|---|---|---|
| `availability` | 5xx error ratio | **99.9%** | rolling 30 days | 0.1% (0.001) | **43.2 min** (43 min 12 s) |
| `latency` | share of requests over 500 ms | **99.0%** | rolling 30 days | 1% (0.01) | **432 min** (7 h 12 min) |

Arithmetic, so it can be checked: a 30-day window is 30 x 24 x 60 = 43,200 minutes. Availability budget: 43,200 x 0.001 = **43.2 min**. Latency budget: 43,200 x 0.01 = **432 min = 7.2 h = 7 h 12 min**.

"Allowed bad time" is a *full-outage equivalent*. A 10% error ratio for 10 minutes consumes the same budget as a 100% outage for 1 minute (0.10 x 10 = 1.0), assuming even traffic. Budgets are really in requests, so traffic-weighted reality differs: errors at peak hours cost more than errors at 03:00.

Why 99.9% and 99.0% rather than higher: the objective is the level at which users stop caring, not the level the system happens to reach. Each additional nine cuts the budget by ten and typically costs far more than the previous one (99.99% over 30 days is only 4.32 minutes). The latency objective is deliberately looser because a slow response degrades the experience, while a failed one ends it.

### 3.1 How fast does burn consume the budget?

*Time to exhaustion = window / burn rate.* A burn rate of 1 consumes exactly the budget over the window; higher burn exhausts it sooner.

| Burn rate | Time to exhaust a 30-day budget |
|---|---|
| 1 | 30 days (720 h) |
| 3 | 10 days (240 h) |
| 6 | 5 days (120 h) |
| 14.4 | about 2.08 days (50 h) |

### 3.2 Hard dependencies cap what the service can achieve

`service.yaml` declares a critical dependency, `orders-db`. A service that needs a dependency to answer cannot be more available than that dependency. For serial hard dependencies, availabilities multiply.

Worked example with a **hypothetical** `orders-db` at 99.95%: to reach 99.9% overall, everything else must deliver 0.999 / 0.9995 = **99.95%**. The 0.1% error budget (43.2 min) is therefore already half spent (21.6 min) on the database's own expected unavailability before shop-api's code, network and deploys get a minute. If the numbers are not like this in your system, the exercise still tells you whether the objective is reachable. See the [DR tiering model](../dr/tiering.md) for the related rule that a critical dependency must sit in the same or a more critical tier than the service that needs it.

---

## 4. Alert policy

Alerts are **multiwindow, multi-burn-rate**: each one fires only when both its long window *and* its short window exceed the burn-rate threshold. Rationale and worked behaviour: [ADR-004](../adr/ADR-004-multiwindow-burn-rate-alerting.md). The policy is fixed in code (`pgctl.slo.BURN_POLICY`) and generated, not hand-edited.

| Severity | Burn rate | Long window | Short window | Budget consumed when it fires | Fires when error ratio exceeds (availability, 99.9%) | Fires when error ratio exceeds (latency, 99.0%) | Route |
|---|---|---|---|---|---|---|---|
| page | 14.4 | 1h | 5m | 2% | 1.44% | 14.4% | Page the on-call, act now |
| page | 6 | 6h | 30m | 5% | 0.6% | 6% | Page the on-call |
| ticket | 3 | 1d | 2h | 10% | 0.3% | 3% | Ticket, handle in business hours |
| ticket | 1 | 3d | 6h | 10% | 0.1% | 1% | Ticket, handle in business hours |

Threshold = burn rate x error budget ratio (0.001 for availability, 0.01 for latency).

Consistency checks (30-day window = 720 h): 14.4 x 1 / 720 = 2%; 6 x 6 / 720 = 5%; 3 x 24 / 720 = 10%; 1 x 72 / 720 = 10%. Each short window is one twelfth of its long window.

Full-outage-equivalent budget consumed at the moment each alert can fire:

| Budget consumed | Availability (budget 43.2 min) | Latency (budget 432 min) |
|---|---|---|
| 2% | 0.864 min (about 52 s) | 8.64 min |
| 5% | 2.16 min (2 min 9.6 s) | 21.6 min |
| 10% | 4.32 min (4 min 19.2 s) | 43.2 min |

What the on-call does when a page arrives: the [SLO burn runbook](../runbooks/slo-burn.md). Each SLO in `service.yaml` links to it.

**Known weakness.** These alerts assume steady traffic. At very low volume, one failed request can look like a catastrophic burn. The load generator in the demo exists to keep the signal meaningful, and production use at low volume needs the mitigations in the SRE Workbook (synthetic traffic, grouping, longer windows).

---

## 5. Error budget policy

The budget exists to be spent: it is the explicit trade between reliability work and feature velocity. A policy that is agreed *before* the budget runs out removes the argument at the worst moment. This one is adapted from the example error budget policy in the SRE Workbook (Appendix B).

Percentages refer to the rolling 30-day window; minutes shown for the availability SLO.

| Budget consumed | Minutes (availability) | State | Required behaviour |
|---|---|---|---|
| Below 50% | under 21.6 | Healthy | Normal delivery cadence. Experiments, including chaos experiments in production, are allowed. |
| 50% up to 100% | 21.6 up to under 43.2 | Caution | The largest contributors to consumption go to the top of the next planning cycle. Changes with elevated risk (schema migrations, infrastructure changes, large rollouts) need a documented review by an SRE. No new production chaos experiments. Weekly burn review. |
| 100% or more | 43.2 or more | Exhausted | Feature releases stop. Only reliability fixes, security patches and fixes for critical defects ship until the service is back within its objective. Daily burn review. Product and engineering management are informed. |
| One incident consumes 20% or more | 8.64 or more | Incident trigger | A postmortem is mandatory and must include at least one high-priority action item that addresses the root cause. |

For the latency SLO the same states apply at 216 min (50%), 432 min (100%) and 86.4 min (20% single incident).

**What counts.** All 5xx responses and all slow requests count, including those caused by deploys, chaos experiments and maintenance. We do not exclude planned maintenance from the SLI. If a decision is made to exclude a class of events (for example load testing by an internal tool, or a verified abuse burst), it requires the service owner and the SRE lead together, is written in the change log of this document with the rationale, and is never applied retroactively to hide an incident.

**Exceptions.** A release during an exhausted budget can proceed only with a recorded decision by the service owner and an engineering manager, naming the business reason and the rollback plan. The existence of the exception process is a safety valve; frequent use is a signal that the objective or the staffing is wrong.

**Production chaos draws from the same budget.** A fault injected on purpose costs the same as the same fault arriving by accident. Run experiments with remaining budget to spare, a defined blast radius and an abort condition. See the [sample postmortem](../postmortems/2026-01-15-pod-kill-checkout.md) for a worked example with the budget arithmetic.

---

## 6. Mapping to `service.yaml`

The relevant fragment of the machine-readable declaration (the `{window}` placeholder is substituted by the generator):

```yaml
spec:
  slos:
    - name: availability
      objective: 99.9
      window: 30d
      sli:
        errorRatio: 'sum(rate(http_requests_total{service="shop-api",code=~"5.."}[{window}])) / sum(rate(http_requests_total{service="shop-api"}[{window}]))'
      runbook: docs/runbooks/slo-burn.md
    - name: latency
      objective: 99.0
      window: 30d
      sli:
        errorRatio: '1 - (sum(rate(http_request_duration_seconds_bucket{service="shop-api",le="0.5"}[{window}])) / sum(rate(http_request_duration_seconds_count{service="shop-api"}[{window}])))'
      runbook: docs/runbooks/slo-burn.md
```

The authoritative copy used by the demo is under `examples/shop-api/after/service.yaml`. Generation and verification of the resulting rules: `make slo-gen`, or `pgctl slo` (see [slo-math.md](../slo-math.md)).

---

## 7. Ownership and escalation

| Role | Responsibility |
|---|---|
| `team-checkout` (service owner) | Owns the SLO, the budget policy and the action items from budget reviews. Approves exceptions. |
| shop-api on-call (rotation within `team-checkout`) | First responder for pages. Follows the [SLO burn runbook](../runbooks/slo-burn.md). |
| `platform-team` | Owns the cluster, observability stack and shared runbooks ([pod crashloop](../runbooks/pod-crashloop.md), [certificate expiry](../runbooks/certificate-expiry.md)). Escalation target for platform-level faults. |
| SRE lead | Co-approves SLI exclusions and risk reviews in the Caution state. |
| Incident commander (assigned per incident) | Runs any incident that is declared; owns communications cadence. |

Roles are deliberately not named people, so the document stays correct when the roster changes.

## 8. Review cadence

| Cadence | Review | Output |
|---|---|---|
| Weekly (Caution or Exhausted states only) | Burn review of the top contributors to budget consumption | Prioritised reliability work |
| Monthly | Budget and alert review: pages per week, false positive pages, budget consumed and by what | Adjustments to runbooks, alerts, thresholds in this document |
| Quarterly | SLO review: are the objectives still the right ones? Are we over- or under-served? Re-check journeys against the metrics available | Revised objectives, or a note recording why they are unchanged |
| After any incident that consumes 20% or more of a budget | [Postmortem](../postmortems/2026-01-15-pod-kill-checkout.md) | Action items with owner and due date |
| On architecture change | Re-evaluate dependency chain and the composite-availability math (section 3.2) | Updated objectives or mitigations |

Changes to this document go through a pull request reviewed by the service owner. Changes to `BURN_POLICY` go through ADR-004's amendment process.

## 9. References

- Google SRE Workbook, chapter 2 "Implementing SLOs" and chapter 5 "Alerting on SLOs".
- Google SRE Workbook, Appendix B, "Example Error Budget Policy".
- Companion documents in this repository: [SLO math](../slo-math.md), [DR tiering](../dr/tiering.md), [runbooks](../runbooks/README.md).
