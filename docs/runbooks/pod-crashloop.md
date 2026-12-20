# Runbook: pod in CrashLoopBackOff

| Field | Value |
|---|---|
| Service | `shop-api` (fictional); the procedure applies to any workload on the cluster |
| Owner | `team-checkout` for application causes; `platform-team` for node and cluster causes |
| Related | [SLO burn](slo-burn.md), [SLO spec](../slo/shop-api-slo-spec.md) |
| Last reviewed | 2026-12-19 |

**Principle: capture the evidence before you change anything.** A crash-looping container keeps the logs of its *previous* run for a short time only. Deleting the pod, restarting the Deployment or editing the spec can destroy the single most useful artifact.

## 0. Setup

```bash
export NS=shop            # confirm with: kubectl get deploy -A | grep shop-api
export APP=shop-api
SEL=$(kubectl get deploy "$APP" -n "$NS" -o json \
  | jq -r '.spec.selector.matchLabels | to_entries | map("\(.key)=\(.value)") | join(",")')
```

## 1. Trigger

Any of:

- A pod status of `CrashLoopBackOff` in `kubectl get pods`.
- A restart-count alert (for example, a rate of container restarts above zero for 15 minutes). With kube-state-metrics deployed:

```promql
increase(kube_pod_container_status_restarts_total{namespace="shop",container="shop-api"}[15m]) > 0
```

- Replicas ready below desired for longer than a rollout should take.

## 2. Impact

`CrashLoopBackOff` is a *symptom*: the kubelet starts the container, it exits, and the kubelet waits an increasing delay before the next attempt (the delay grows exponentially and is capped at about five minutes by default; verify against your Kubernetes version). During the wait the pod serves nothing.

| Situation | Effect |
|---|---|
| One of N replicas looping | Capacity loss of 1/N. Error ratio may stay within budget, but redundancy is gone: the next fault is an outage. |
| All replicas looping | Total outage of the service. Treat as SEV1 and follow [SLO burn](slo-burn.md). |
| Looping started with a rollout | The rollout stalls because the new pods never become ready. Old pods stay up, so capacity falls by at most the rollout's `maxUnavailable` setting. Watch `kubectl rollout status`. |
| A sidecar or init container looping | The main container may never start or never become ready. Check *all* containers. |

## 3. Triage (five minutes, read-only)

```bash
# 1. The shape of the problem
kubectl get pods -n "$NS" -l "$SEL" -o wide

# 2. What Kubernetes thinks happened: last state, exit code, reason, probe failures
POD=<pod-name>
kubectl describe pod "$POD" -n "$NS"

# 3. Evidence from the previous (crashed) run. Do this before anything else changes.
kubectl logs "$POD" -n "$NS" --previous --all-containers --tail=200 > "crashloop-$POD-previous.log"
kubectl logs "$POD" -n "$NS" --all-containers --tail=200            > "crashloop-$POD-current.log"
kubectl get pod "$POD" -n "$NS" -o yaml                              > "crashloop-$POD.yaml"

# 4. Events, newest last
kubectl get events -n "$NS" --field-selector involvedObject.name="$POD" --sort-by=.lastTimestamp

# 5. Last termination state, compactly
kubectl get pod "$POD" -n "$NS" \
  -o jsonpath='{range .status.containerStatuses[*]}{.name}{"\t"}{.lastState.terminated.reason}{"\t"}{.lastState.terminated.exitCode}{"\n"}{end}'
```

## 4. Decision tree

Read the **last terminated state** (reason and exit code), then branch.

```mermaid
flowchart TD
    A["CrashLoopBackOff"] --> B{"lastState.terminated.reason"}
    B -->|"OOMKilled"| OOM["Memory limit exceeded.<br/>See OOM branch"]
    B -->|"Error, exit code 1 or 2"| APP["Application exited.<br/>Read the previous logs"]
    B -->|"Error, exit code 137<br/>reason not OOMKilled"| K9["SIGKILL: external kill.<br/>Check node pressure, eviction,<br/>failed liveness probe, chaos"]
    B -->|"Error, exit code 143"| TERM["SIGTERM: graceful stop requested.<br/>Check liveness probe and rollout"]
    B -->|"Error, exit code 139"| SEG["Segmentation fault:<br/>native crash, bad base image"]
    B -->|"ContainerCannotRun /<br/>CreateContainerConfigError"| CFG["Config or secret missing,<br/>bad command, bad mount"]
    B -->|"Completed but restarting"| CMP["Process exits 0 too early.<br/>Command or entrypoint is wrong"]
    B -->|"No terminated state, probe events"| PRB["Liveness probe killing a<br/>healthy but slow container"]
```

### OOMKilled

Exit code 137 with reason `OOMKilled` means the container exceeded its memory limit and was killed by the kernel.

1. Compare the working set with the limit (cAdvisor and kube-state-metrics):

```promql
max by (pod) (container_memory_working_set_bytes{namespace="shop",container="shop-api"})
/
max by (pod) (kube_pod_container_resource_limits{namespace="shop",container="shop-api",resource="memory"})
```

2. A flat line at the limit right after start means the limit is below the steady-state need (a **sizing** problem). A line that climbs steadily until the kill is a **leak or unbounded cache**. A spike on a specific request pattern is a **load or payload** problem.
3. Mitigate: raise the limit temporarily, which is a change to the manifest so use the normal rollout path; do not hand-edit a running pod. Then fix the actual cause. Raising a limit on a leaking process only makes the next crash slower and larger.

### Application error (exit code 1, 2, or any non-zero)

1. Read the last 200 lines of the *previous* log. The cause is usually in the final ten lines: a stack trace, a refused connection, a failed migration, an invalid config value.
2. Ask what changed: new image tag, new config, new secret, new dependency version. `kubectl rollout history deploy/"$APP" -n "$NS"`.
3. If it began with a rollout, **roll back first**, investigate second: `kubectl rollout undo deploy/"$APP" -n "$NS"`.
4. If the failure is a dependency (database unreachable, DNS failure), the crash loop is the application *correctly* refusing to run; fix or work around the dependency and ensure the app starts without it only if that is a conscious design decision.

### Exit code 137 without `OOMKilled`, or exit code 143

Someone or something stopped the container. Candidates:

- **Liveness probe failure.** `kubectl describe pod` shows `Liveness probe failed` events. If the container is healthy but slow to start, the liveness probe is killing it. Use a `startupProbe` to protect slow starts instead of stretching liveness timing, and keep liveness checks shallow (never call dependencies in a liveness probe, or a dependency outage restarts your whole fleet).
- **Node pressure or eviction.** `kubectl describe node <node>` and look at conditions `MemoryPressure`, `DiskPressure`, `PIDPressure`.
- **Deliberate fault injection.** An active chaos experiment will look exactly like this. Check the experiment status before debugging.
- **Termination during rollout** (143): normal when old pods are replaced; abnormal if a pod restarts in place repeatedly.

### Configuration problems

`CreateContainerConfigError` means a referenced ConfigMap, Secret or key does not exist (check names and namespaces); `ContainerCannotRun` points at the command, working directory or an unexecutable file. Both are visible in `kubectl describe pod` events, and neither produces application logs because the process never started.

```bash
kubectl get configmap,secret -n "$NS"
kubectl describe pod "$POD" -n "$NS" | sed -n '/Events:/,$p'
```

### Init container looping

`kubectl get pod "$POD" -n "$NS"` shows `Init:CrashLoopBackOff`. Use `kubectl logs "$POD" -n "$NS" -c <init-container-name> --previous`.

## 5. Mitigation

| Option | Action | Notes |
|---|---|---|
| Roll back | `kubectl rollout undo deploy/"$APP" -n "$NS"` | Preferred when a rollout caused it. |
| Fix forward | Change the manifest and apply through the normal pipeline | Use when rollback is unsafe (see [SLO burn: when to roll back](slo-burn.md#when-to-roll-back)). |
| Add capacity while you fix | `kubectl scale deploy/"$APP" -n "$NS" --replicas=<N>` | Only if healthy replicas exist and the cause is not shared. Replicas of a crash-looping version crash too. |
| Isolate a bad node | `kubectl cordon <node>` and drain with care | If the loop is node-specific. |
| Do **not** | `kubectl delete pod` as a first move, `rollout restart` to "see if it helps", disable probes without understanding them | Each destroys evidence or hides the defect. |

## 6. Verification

- [ ] `kubectl get pods -n "$NS" -l "$SEL"` shows all pods `Running` and ready, with a restart count that is no longer increasing.
- [ ] No new restarts for at least 15 minutes. The kubelet resets the back-off after a container has run successfully for a while, so a pod that survives the back-off cap has actually recovered.
- [ ] `kubectl rollout status deploy/"$APP" -n "$NS"` completes.
- [ ] 5m error ratio and p99 latency are back to baseline (queries in [SLO burn, section 4](slo-burn.md#4-dashboards-and-queries)).

## 7. Escalation

| When | Escalate to |
|---|---|
| All replicas crash-looping | Declare an incident, follow [SLO burn](slo-burn.md#8-escalation) |
| Cause is the node (pressure, kernel, disk) | `platform-team` on-call |
| Cause is a base image or runtime defect | `platform-team` and the image owner |
| Cause is a dependency outage | The owning team's on-call |

## 8. Post-incident

- Capture the logs and `describe` output you saved in the incident record.
- Was the crash visible *before* it affected users? A crash loop on one replica out of three that raised no alert is a **detection** action item.
- Could it have been **prevented** earlier? Candidates: a readiness gate that fails the rollout before it replaces healthy pods, a canary stage, resource requests and limits set from measured use, a pre-merge test that starts the container with production-shaped config.
- Is there a `pgctl` rule that would have flagged the missing control (for example resource limits or probes)? Propose it through the normal rule process.
