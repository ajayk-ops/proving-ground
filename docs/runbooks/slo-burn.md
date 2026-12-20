# Runbook: shop-api SLO burn (page level)

| Field | Value |
|---|---|
| Service | `shop-api` (fictional checkout API of `example-corp`) |
| Applies to | The two page-severity burn alerts generated from the SLO declaration: **14.4x over 1h/5m** and **6x over 6h/30m**. Ticket-severity burn is covered in [section 9](#9-ticket-level-burn) |
| Owner | `team-checkout` |
| Related | [SLO spec](../slo/shop-api-slo-spec.md), [ADR-004](../adr/ADR-004-multiwindow-burn-rate-alerting.md), [pod crashloop](pod-crashloop.md), [certificate expiry](certificate-expiry.md), [regional outage and storage failover](regional-outage-storage-failover.md) |
| Last reviewed | 2026-12-19 |

**Principle: mitigate first, diagnose second.** The fastest way to stop an SLO burn is usually to undo the last change or shed load, not to find the root cause. Root cause is a postmortem activity.

## 0. Setup

Commands assume a shell with `kubectl` access to the cluster and `jq`. Substitute your namespace. Label selectors vary, so derive the selector from the Deployment instead of guessing it.

```bash
export NS=shop            # confirm with: kubectl get deploy -A | grep shop-api
export APP=shop-api
SEL=$(kubectl get deploy "$APP" -n "$NS" -o json \
  | jq -r '.spec.selector.matchLabels | to_entries | map("\(.key)=\(.value)") | join(",")')
echo "$SEL"
```

PromQL below uses the demo service's metrics: `http_requests_total{service,code}` and `http_request_duration_seconds` (histogram; the latency SLO uses the `le="0.5"` bucket). Queries marked *(kube-state-metrics)* or *(cAdvisor)* depend on those exporters being deployed; if they are not, use the `kubectl` equivalents.

## 1. Trigger

A page-severity alert fired for the availability or latency SLO. By construction, both the long and short windows exceeded the burn threshold, so the problem is real and still happening (at least as of the short window).

| Alert tier | What it means | Budget gone when it fires (30-day, 99.9%) | Exhaustion if it continues |
|---|---|---|---|
| 14.4x, 1h and 5m | Error ratio above 1.44% in both windows | 2% = 0.864 min equivalent | about 50 hours |
| 6x, 6h and 30m | Error ratio above 0.6% in both windows | 5% = 2.16 min equivalent | about 5 days |

For the latency SLO (99.0%), thresholds are ten times higher in ratio terms: 14.4% and 6% of requests over 500 ms.

## 2. Impact

- **CUJ-1, checkout:** users cannot complete purchases, or are retrying. Check for duplicate-order risk if clients retry non-idempotent calls.
- **Revenue and support:** impact is proportional to the error ratio times traffic. A 5% error ratio is not "5% of the damage": it is one in twenty customers failing.
- **Severity guide**
  - **SEV2 (default for a page):** partial failure, mitigation in progress.
  - **SEV1:** checkout failing for most users (error ratio of roughly 10% or more, or a full outage), or any risk of data loss or security impact. Declare an incident, assign an incident commander, follow [section 8](#8-escalation).

## 3. First five minutes

1. Acknowledge the page. If SEV1, open the incident channel and name an incident commander (IC) role.
2. Confirm it is still happening: run the 5-minute error ratio (section 4). If it has already dropped below 0.1%, it was a short event; go to [section 6](#6-verification) and keep watching.
3. Which SLO paged: availability or latency? The branch below differs.
4. Ask the one question that decides most incidents: **what changed?** Deploys, config, feature flags, infrastructure, upstream dependencies, traffic.

```bash
kubectl rollout history deploy/"$APP" -n "$NS" | tail -5
kubectl get events -n "$NS" --sort-by=.lastTimestamp | tail -20
kubectl get pods -n "$NS" -l "$SEL" -o wide
```

## 4. Dashboards and queries

**Is the error budget being burned, and how fast?**

```promql
# 5m error ratio (the short window of the top page tier)
sum(rate(http_requests_total{service="shop-api",code=~"5.."}[5m]))
/
sum(rate(http_requests_total{service="shop-api"}[5m]))

# burn rate over 1h (compare to 14.4); 0.001 is the 99.9% budget ratio
(
  sum(rate(http_requests_total{service="shop-api",code=~"5.."}[1h]))
  /
  sum(rate(http_requests_total{service="shop-api"}[1h]))
) / 0.001

# fraction of the 30-day availability budget consumed (1.0 = 100%)
(
  sum(rate(http_requests_total{service="shop-api",code=~"5.."}[30d]))
  /
  sum(rate(http_requests_total{service="shop-api"}[30d]))
) / 0.001
```

**Where are the errors?**

```promql
# by status code
sum by (code) (rate(http_requests_total{service="shop-api",code=~"5.."}[5m]))

# by scrape target: is one instance (or one zone's worth) responsible?
sum by (instance) (rate(http_requests_total{service="shop-api",code=~"5.."}[5m]))
/
sum by (instance) (rate(http_requests_total{service="shop-api"}[5m]))
```

**Latency**

```promql
# share of requests slower than 500 ms (the latency SLI error ratio)
1 - (
  sum(rate(http_request_duration_seconds_bucket{service="shop-api",le="0.5"}[5m]))
  /
  sum(rate(http_request_duration_seconds_count{service="shop-api"}[5m]))
)

# p99 estimate, for a dashboard (not for the SLI)
histogram_quantile(0.99,
  sum by (le) (rate(http_request_duration_seconds_bucket{service="shop-api"}[5m])))
```

**Traffic: a spike or a collapse both matter**

```promql
# current request rate relative to the same time last week
sum(rate(http_requests_total{service="shop-api"}[5m]))
/
sum(rate(http_requests_total{service="shop-api"}[5m] offset 1w))
```

A ratio far below 1 with *no* errors can mean traffic is not reaching the service at all (DNS, certificate, load balancer). Server-side metrics are blind to that. Check an external probe and the [certificate expiry runbook](certificate-expiry.md).

**Saturation and restarts**

```promql
# restarts in the last 15m (kube-state-metrics)
increase(kube_pod_container_status_restarts_total{namespace="shop",container="shop-api"}[15m])

# CPU throttling ratio (cAdvisor)
sum(rate(container_cpu_cfs_throttled_periods_total{namespace="shop",container="shop-api"}[5m]))
/
sum(rate(container_cpu_cfs_periods_total{namespace="shop",container="shop-api"}[5m]))

# memory working set (cAdvisor)
max by (pod) (container_memory_working_set_bytes{namespace="shop",container="shop-api"})
```

## 5. Decision tree and mitigation

```mermaid
flowchart TD
    P["Page: SLO burn"] --> S{"Is the 5m error ratio<br/>still above the SLO threshold?"}
    S -->|"No"| W["Watch 30 min, section 6.<br/>Note the event for budget review"]
    S -->|"Yes"| C{"Change in the last 2 hours?<br/>deploy, config, flag, infra"}
    C -->|"Yes"| RB["Rollback or revert the change<br/>(see when to roll back below)"]
    C -->|"No"| T{"Traffic anomaly?"}
    T -->|"Spike"| SC["Scale out, rate limit,<br/>shed non-critical load"]
    T -->|"Collapse, few errors"| EDGE["Suspect edge path: DNS, TLS,<br/>load balancer. Check external probe"]
    T -->|"Normal"| D{"Errors concentrated<br/>on one instance or zone?"}
    D -->|"Yes"| ISO["Capture evidence, then isolate:<br/>cordon node, replace pod"]
    D -->|"No"| DEP{"Dependency failing?<br/>database, payment, queue"}
    DEP -->|"Yes"| DG["Degrade gracefully, open circuit,<br/>fail over per dependency runbook"]
    DEP -->|"No"| SAT{"Saturation or restarts?"}
    SAT -->|"Yes"| CL["Pod crashloop runbook,<br/>scale, raise limits"]
    SAT -->|"No"| ESC["Escalate: platform-team and IC.<br/>Open a parallel investigation"]
    RB --> V["Verify, section 6"]
    SC --> V
    EDGE --> V
    ISO --> V
    DG --> V
    CL --> V
    ESC --> V
```

### Mitigation ladder (least invasive and most reversible first)

| # | Action | Command or step | Reversible | Use when |
|---|---|---|---|---|
| 1 | Pause an in-flight rollout | `kubectl rollout pause deploy/"$APP" -n "$NS"` | Yes (`resume`) | A rollout is progressing and errors started with it. This stops further pods updating; it does not revert. |
| 2 | Roll back | `kubectl rollout undo deploy/"$APP" -n "$NS"` then `kubectl rollout status deploy/"$APP" -n "$NS"` | Yes (roll forward) | Onset matches a change. See the rules below. |
| 3 | Disable the change without redeploying | Flip the feature flag or revert the config | Yes | The change was behind a flag. Faster and safer than a rollback. |
| 4 | Scale out | `kubectl scale deploy/"$APP" -n "$NS" --replicas=<N>`. If a HorizontalPodAutoscaler manages the Deployment, raise its `minReplicas` instead, or it will scale back | Yes | Saturation, CPU throttling, or a lost replica. Check that the datastore can take the extra connections first. |
| 5 | Shed or degrade | Rate limit, disable non-critical features (recommendations, analytics calls), serve cached responses | Yes | A dependency is slow or the service is overloaded. Protect checkout (CUJ-1) at the expense of everything else. |
| 6 | Isolate a bad instance or zone | `kubectl cordon <node>`; delete the bad pod **after** capturing logs and `describe` output | Mostly | Errors concentrate on one instance or one zone. |
| 7 | Fail over a dependency or a region | Follow the dependency's own runbook, for storage see [regional outage and storage failover](regional-outage-storage-failover.md) | **Often not** | Only with explicit sign-off: some failovers lose data. |

### When to roll back

Roll back **without waiting for root cause** when all of these hold:

1. The error onset is within roughly one short-window length (5 to 30 minutes) of a deploy, config change, flag flip or infrastructure change. Compare the first-error timestamp (section 4 queries) with `kubectl rollout history` and the CI deploy log.
2. The rollback is safe: no irreversible data migration shipped with the change.
3. You do not yet understand the cause. If you do, and a verified one-line fix is faster than a rollback, that is the rare case to roll forward.

**Roll forward or hold instead of rolling back when:**

- The change included a database or schema migration that the previous version cannot read. Rolling back the application would convert a partial outage into data errors. Follow the expand-and-contract discipline; mitigate by flag or feature degradation.
- The previous version has a known vulnerability or a defect worse than the current one.
- Error onset **predates** the last change by more than a window length. Rolling back loses time and removes your only clean comparison.

Do not "restart everything" as a diagnostic. Restarting destroys the evidence (logs, memory state, connection state) that explains the failure and often hides it until it recurs.

## 6. Verification

Do not close the incident on the first green graph.

- [ ] 5m error ratio below the SLO ratio (0.1% for availability, 1% for latency), and stable.
- [ ] The paging alert has resolved, which implies the short window has recovered.
- [ ] Latency p99 and request rate are back to their baseline shape (compare with `offset 1w`).
- [ ] No growth in restarts (`increase(kube_pod_container_status_restarts_total ...[15m])` is 0).
- [ ] An external probe of the checkout path succeeds, from outside the cluster.
- [ ] Hold for at least 30 minutes without regression (six times the 5-minute short window).
- [ ] If you rolled back: record exactly what was reverted and freeze redeploys of the bad version.

## 7. Communications

Post an initial message within 10 minutes of declaring SEV1 or SEV2, then on a fixed cadence (every 30 minutes for SEV1, every hour for SEV2) even when there is nothing new. Silence reads as "nobody is working on it".

```text
[INCIDENT] shop-api checkout degraded - SEV<1|2> - <HH:MM>Z
Status: Investigating | Identified | Mitigating | Monitoring | Resolved
Impact: <who is affected, what fails, approximate share of requests, since HH:MMZ>
What we know: <facts only; no guesses about cause>
What we are doing: <current action> (owner: <role>)
Next update: <HH:MM>Z
Incident commander: <role>
```

Resolved message: what was impacted and for how long, what fixed it, what happens next (postmortem date), and who to contact. Avoid naming individuals or components as the cause in external messages; describe the effect on customers.

## 8. Escalation

| After | Escalate to | Why |
|---|---|---|
| 15 minutes with no mitigation (14.4x page) | `platform-team` on-call and the `team-checkout` service owner | Cluster or platform faults are outside the application on-call's reach |
| 30 minutes, or immediately for SEV1 | Incident commander | Coordination and communications become a job of their own |
| Dependency implicated | The owning team's on-call (database, payments) | They hold the dashboards and the failover levers |
| Any hint of data exposure, tampering or abuse | Security on-call | Preserve evidence; do not "clean up" |
| A failover that may lose data is on the table | Service owner and data owner together | The decision is irreversible; see the failover runbook |

## 9. Ticket-level burn

The 3x/1d and 1x/3d tiers file a ticket instead of paging. Treat them as a leak: find the dominant source of errors during business hours with the queries in section 4, `sum by (code)` and `sum by (instance)`, plus the error log. A ticket-level burn that nobody resolves becomes a page-level burn in a few days, and a budget freeze in a few weeks.

## 10. Post-incident

1. **Record the cost.** Budget consumed by this incident: error ratio over the incident window x its length / budget. Example: 5% errors for 20 minutes = 0.05 x 20 = 1.0 min equivalent = 1.0 / 43.2 = 2.3% of the monthly availability budget.
2. **Apply the policy.** At 20% of a budget consumed by one incident (8.64 min equivalent), a postmortem with at least one high-priority action is mandatory. At 50% or 100% consumed in total, the [error budget policy](../slo/shop-api-slo-spec.md#5-error-budget-policy) changes what ships. Below those, a short written summary is still good practice.
3. **Write it blameless.** Use `pgctl postmortem new` for a skeleton and `pgctl postmortem lint` to check it. A worked example: [the pod-kill postmortem](../postmortems/2026-01-15-pod-kill-checkout.md).
4. **Close the loop.** Every action item has a type (prevent, detect, mitigate, process), an owner role and a due date. Check whether a new `pgctl` rule or a chaos experiment would have caught this class of failure before production.

### Known weaknesses from chaos experiments

Fault injection against the demo has already shown a failure mode this runbook should anticipate. The sample experiment (synthetic) killed pods with `SIGKILL` every 30 seconds for three minutes. Redundancy held, but every kill left a short burst of failed requests (requests routed to the dead pod fail until endpoint removal propagates), and the window error ratio reached 0.31% against a 0.1% threshold. It burned about 0.022% of the monthly budget and **no alert fired**, because three minutes at about 3x burn is below every page threshold. Lesson for responders: a page does not exist for every user-visible blip, so an absence of alerts is not an absence of impact; when users report failures that the dashboards do not show, check connection resets and restarts per pod. See the [postmortem](../postmortems/2026-01-15-pod-kill-checkout.md) and its source result under `infra/chaos/results/`.
