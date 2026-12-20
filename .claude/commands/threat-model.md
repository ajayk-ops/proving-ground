---
description: "STRIDE + agentic threat model for a service or for this repo's agent layer"
argument-hint: "<service-or-component>"
allowed-tools: Read Grep Glob Write Edit Bash(pgctl *)
---
Run the `threat-model` skill for: $ARGUMENTS

Cite code and tests for every claimed mitigation; rate prompt-only mitigations as weak. Use the
`security-auditor` subagent for evidence on IaC and workflows, and propose `red-team` exercises for threats
that lack an automated test.
