# Runbooks

A runbook is a decision aid for a tired person at 3 a.m., not an essay. Each one here follows the same skeleton so that the on-call can find the same section in the same place under stress.

| Runbook | Use when | Scope |
|---|---|---|
| [slo-burn.md](slo-burn.md) | A page-level SLO burn alert fires for `shop-api` | Triage tree, queries, mitigation ladder, when to roll back, comms template |
| [pod-crashloop.md](pod-crashloop.md) | A pod is in `CrashLoopBackOff` or restarts keep rising | Evidence capture, exit-code decision tree, mitigation |
| [certificate-expiry.md](certificate-expiry.md) | A certificate is approaching expiry, or clients see handshake failures | Why server-side SLIs are blind to it, renewal and chain checks |
| [node-pressure.md](node-pressure.md) | A node reports memory, disk or PID pressure, or pods are being evicted | Which pressure, cordon and drain through the eviction path, capacity and sizing |
| [regional-outage-storage-failover.md](regional-outage-storage-failover.md) | The primary region of a geo-redundant Azure Storage account is impaired | A *decision* runbook: when to fail over, what is lost, how to verify and fail back |

## Standard sections

1. **Trigger:** exactly which signal or symptom puts you here.
2. **Impact:** what is broken for whom, and how bad is it, so severity is a lookup not a debate.
3. **Dashboards and queries:** copy-paste PromQL and CLI, written against the demo service's metrics (`http_requests_total`, `http_request_duration_seconds`).
4. **Decision tree:** a diagram or a short list that ends in an action, not a diagnosis.
5. **Mitigation:** ordered from least invasive and most reversible, with the command.
6. **Verification:** explicit checks, plus how long to watch before closing.
7. **Escalation:** who, after how long, and why.
8. **Post-incident:** what to record, which policy applies, what to turn into an action item.

## Writing principles

- **Mitigate before diagnosing.** Rollback and load shedding beat root-causing during an incident.
- **Evidence first.** Capture logs and state before restarting anything, then change things.
- **Say what is irreversible.** If a step cannot be undone (a failover, a deletion), mark it, name who must approve it, and say what is lost.
- **Hedge vendor behaviour.** Where a runbook depends on a cloud product's behaviour, cite the official documentation, tag what is unverified, and do not invent features.
- **Roles, not names.** On-call, incident commander and owners are roles, so the runbook outlives the roster.
- **Test them.** A runbook that has never been run is a hypothesis. Chaos experiments and the [DR test plan](../dr/dr-test-plan.md) are how it earns trust.

## Conventions used in commands

```bash
export NS=shop              # namespace; confirm in the manifests under examples/shop-api/after/k8s
export APP=shop-api
```

Label selectors differ between deployments, so runbooks derive the selector from the Deployment instead of assuming one. Queries tagged *(kube-state-metrics)* or *(cAdvisor)* need those exporters; the equivalent `kubectl` command is given where one exists.

## Template

```markdown
# Runbook: <symptom>

| Field | Value |
|---|---|
| Service | ... |
| Owner | <role> |
| Related | links |
| Last reviewed | YYYY-MM-DD |

## 1. Trigger
## 2. Impact
## 3. Triage
## 4. Dashboards and queries
## 5. Decision tree and mitigation
## 6. Verification
## 7. Escalation
## 8. Post-incident
```
