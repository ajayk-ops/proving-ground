---
name: chaos-gameday
description: "Plan, run (on kind only), and close out a chaos game day for a service: pick a hypothesis tied to an SLO, design the experiment with blast radius and abort conditions, collect the result JSON, and hand off to blameless-postmortem. Use when asked to test resilience, run a game day, inject faults, or prove a failover or redundancy claim."
when_to_use: "Triggers include \"chaos\", \"game day\", \"kill pods\", \"prove it survives\", \"inject latency\", \"failover test\"."
argument-hint: "<service-or-claim>"
allowed-tools: Read Grep Glob Write Edit Bash(pgctl *)
---

# Chaos game day

Resilience is a hypothesis until an experiment fails to break it. Experiments here are executed against a
**local kind cluster**; the repo's hooks block mutating `kubectl`/`helm` on any other context.

## Roles in this workflow
- `chaos-engineer` subagent designs the spec (no shell: it cannot apply anything).
- A human (or `make e2e`) executes it on kind.
- `postmortem-writer` writes it up. `evidence-verifier` checks any pass/fail claims in the write-up.

## Phases
1. **Pick the claim.** Start from a failed or open finding (`pgctl assess`) or a stated objective
   ("survives loss of one pod without breaching availability"). Write the hypothesis as
   *When <fault>, <SLO metric> stays within <threshold> because <mechanism>.*
2. **Design** with `chaos-engineer`: use [references/experiment-template.md](references/experiment-template.md).
   Reject the design unless it has: an SLO-based steady state, a refutation criterion, max blast radius,
   executable abort conditions, and a rollback.
3. **Pre-flight** ([references/preflight-checklist.md](references/preflight-checklist.md)): replicas >= 2,
   PodDisruptionBudget present, dashboards and alert rules loaded, baseline steady state observed for
   at least one full evaluation window, context is `kind-*`.
4. **Run** (human or `make e2e`): inject, observe, abort on the stated conditions. Record timestamps.
5. **Record** the result JSON (contract section 6). Mark drills `"synthetic": true`. Outcome is exactly one of
   `hypothesis_confirmed`, `hypothesis_refuted`, `aborted`. An aborted run is a result, not a failure to
   try again immediately.
6. **Learn**: run `pgctl postmortem new --from-experiment <result.json> --out <draft.md>`, then the `postmortem-writer` subagent. A refuted
   hypothesis produces action items (prevent/detect/mitigate/process) with owners and dates.
7. **Close the loop**: add or tighten the rule/gate that would have caught it
   (hand to `rule-author`), and re-run the experiment after the fix. A fix without a re-run is a claim.

## Fault menu (kind-appropriate)
Pod kill, container CPU/memory pressure, network latency/loss between two services, DNS failure,
dependency 5xx injection, node drain. Zone/region failure is **simulated** (label-based) on kind and must
be described as a simulation, never as proof of cloud zone resilience.

## Rules
- No fault without an abort condition. No run without a rollback.
- Never widen blast radius mid-experiment. Never run unattended. Never target non-kind contexts.
- If the hypothesis holds, say what you did *not* test (the experiment bounds the claim).
