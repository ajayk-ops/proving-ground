# Runbook: node pressure (memory, disk, PIDs) and evictions

| Field | Value |
|---|---|
| Service | `shop-api` (fictional); the procedure applies to any workload on the cluster |
| Owner | `platform-team` (nodes); `team-checkout` for workload sizing |
| Related | [SLO burn](slo-burn.md), [pod crashloop](pod-crashloop.md) |
| Last reviewed | 2026-12-19 |

**Principle: drain a pressured node through the eviction path; do not kill pods by hand.** Draining respects PodDisruptionBudgets, so it moves load without turning one problem into an outage. A direct `kubectl delete pod` does not consult the budget.

## 1. Trigger

- A node condition `MemoryPressure`, `DiskPressure` or `PIDPressure` is `True`, or the node is `NotReady`.
- Pods are being evicted, or the scheduler reports pods `Pending` for lack of resources.

```promql
# node under pressure (kube-state-metrics)
kube_node_status_condition{condition=~"MemoryPressure|DiskPressure|PIDPressure",status="true"} == 1

# evicted pods (kube-state-metrics)
sum by (namespace) (kube_pod_status_reason{reason="Evicted"})

# memory headroom and root filesystem headroom (node exporter)
node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes
node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}
```

## 2. Impact

Pressure makes the kubelet reclaim resources by evicting pods, so replicas on that node disappear on the kubelet's schedule, not yours. With three replicas spread across nodes, one node's loss costs a third of capacity and every eviction wave costs a burst of failed requests ([see the postmortem](../postmortems/2026-01-15-pod-kill-checkout.md) for the cost of an abrupt pod loss). If several nodes are pressured at once, treat it as a capacity incident and follow [SLO burn](slo-burn.md).

In the local kind demo, "nodes" are containers sharing one host, so pressure on the host shows up on every node at once. That is a limit of the demo, not of the runbook ([ADR-008](../adr/ADR-008-zero-cost-infrastructure.md)).

## 3. Triage (read-only)

```bash
NODE=<node-name>
kubectl describe node "$NODE" | sed -n '/Conditions:/,/Addresses:/p;/Allocated resources:/,/Events:/p;/Events:/,$p'
kubectl top node "$NODE"                                  # needs metrics-server
kubectl get pods -A -o wide --field-selector spec.nodeName="$NODE"
kubectl get events -A --sort-by=.lastTimestamp | grep -i -E "evict|pressure|oom" | tail -20
```

## 4. Decision tree

| Condition | Usual causes | First action |
|---|---|---|
| `MemoryPressure` | Pods without memory limits or with limits far above requests; a leak; too many pods per node | Find the top memory consumers (`kubectl top pod -A --sort-by=memory`). Cordon the node, then drain. Fix requests and limits in the manifest |
| `DiskPressure` | Container image accumulation, unrotated logs, large `emptyDir` volumes | Check which of the node's filesystems is full; let the kubelet's image garbage collection run; remove or bound the offender, then drain if it does not clear |
| `PIDPressure` | A process or thread leak, or a fork storm in one workload | Identify the workload by PID count per pod; cordon and drain; fix the leak |
| `NotReady` | Kubelet or runtime stopped, network loss, host failure | Escalate to `platform-team`; do not wait to drain if the node is unreachable, workloads reschedule once the control plane marks it lost |

Eviction ordering is decided by the kubelet from each pod's resource usage relative to its requests and its priority; pods with no requests (best effort) are the most exposed. Verify details for your Kubernetes version.

## 5. Mitigation

```bash
kubectl cordon "$NODE"                                    # stop new pods landing here
kubectl drain "$NODE" --ignore-daemonsets --delete-emptydir-data --timeout=10m
```

- Drain uses the Eviction API, so it honours PodDisruptionBudgets. If it blocks on a budget, that is the budget doing its job: add capacity or wait for replacements to become Ready, do not delete pods directly.
- Add node capacity if the cluster is simply full. Raise memory requests and limits to realistic values so the scheduler can place pods correctly.
- Restore the node only after the cause is fixed: `kubectl uncordon "$NODE"`.

## 6. Verification

- [ ] The pressure condition is `False` and stays so for at least 15 minutes.
- [ ] All `shop-api` replicas are Ready and spread across at least two nodes (`kubectl get pods -n shop -o wide`).
- [ ] 5-minute error ratio and p99 latency are back to baseline ([queries](slo-burn.md#4-dashboards-and-queries)).
- [ ] No pods are stuck `Pending`.

## 7. Escalation

| When | Escalate to |
|---|---|
| More than one node pressured, or `NotReady` | `platform-team` on-call immediately |
| Capacity cannot be added in time | Incident commander; consider load shedding per [SLO burn](slo-burn.md#mitigation-ladder-least-invasive-and-most-reversible-first) |
| Cause is a specific workload | That workload's owning team |

## 8. Post-incident

Action items are usually **prevent** (requests and limits from measured use, a node-level alert before the kubelet starts evicting, log and image retention) or **detect** (alert on node headroom, not on evictions after the fact). Check whether a `pgctl` rule for missing resource requests and limits applies; see [rules.md](../rules.md).
