---
description: "Plan a chaos game day (kind only): hypothesis, blast radius, abort conditions; hand off to postmortem"
argument-hint: "<service-or-claim-to-test>"
allowed-tools: Read Grep Glob Write Edit Bash(pgctl *)
---
Run the `chaos-gameday` skill for: $ARGUMENTS

Delegate the experiment design to the `chaos-engineer` subagent and write the spec under
`infra/chaos/experiments/`. Do not execute faults yourself: execution is a human step (or `make e2e`) on a
`kind-*` context, and the repo hooks block mutating cluster commands elsewhere. Finish by stating what the
experiment can and cannot prove.
