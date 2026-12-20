# ADR-010: Contract-first parallel agent build

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [ADR-002](ADR-002-deterministic-core-llm-at-edges.md), [ADR-006](ADR-006-hooks-as-guardrails.md), [agentic-workflow.md](../agentic-workflow.md)

## Context and problem statement

The repository spans an assessment engine, SLO and redundancy math, a demo service with Kubernetes and Terraform examples, a Claude layer (agents, hooks, MCP), CI and security configuration, and documentation. Built serially by one agent or one person, it would take long and would bias every component toward whichever part was written first. Built in parallel by several agents with no shared plan, the pieces would not fit: three different report shapes, two different rule-ID schemes, make targets that CI does not call.

**How do we get the speed of parallel work without paying for it at integration time?**

## Decision drivers

- Components must integrate without a rewrite phase.
- Agents have no shared memory. Whatever they must agree on has to be written down where each can read it.
- Failures must be attributable to a component, not smeared across several.
- Honest verification: every agent reports what it actually ran.

## Considered options

### Option 1: One agent, sequential build

- Good: coherent by default; no coordination overhead.
- Bad: slow; context window pressure on a repository this size; late components inherit early mistakes; no independent perspective on any component.

### Option 2: Parallel agents with free-form coordination

Give each agent a goal and let them discover each other's work in the shared tree.

- Good: minimal up-front effort.
- Bad: races on shared files, duplicated utilities, drifting names and schemas. The integration cost is deferred, not removed, and it lands on the person with the least context.

### Option 3: Contract first, then parallel build, then integrate and verify (chosen)

Before any agent starts, write a **contract** that fixes the seams:

| Contract section | What it fixes | Why it matters |
|---|---|---|
| Hard rules | Clean room, no secrets, honest verification, quality bar, what not to touch | Applies identically to every agent |
| Ownership map | Disjoint path sets per agent | Eliminates merge conflicts and "who owns this file?" |
| Python API signatures | Function names and shapes at the seams (`assess`, `diff_reports`, `error_budget`, `generate_rules`, `from_experiment`, ...) | Components can be written against each other before either exists |
| Data schemas | `service.yaml`, `pgctl.report/v1`, chaos result JSON, rule-ID scheme | Producers and consumers agree on shape, not just on intent |
| Shared names | Make targets and CLI commands that CI and docs refer to | Docs and workflows are written against names, not guesses |
| Reporting format | A bounded final report: files, tests and results, deviations, anything unverified | Integration starts from facts |

Each agent builds only its own paths against the contract, reports deviations instead of silently editing someone else's files, and states exactly what it ran. A maintainer-supervised integration pass then wires, runs the whole suite and reconciles.

## Decision outcome

Chosen: **Option 3.**

### Consequences

- **Good:** Components can be built simultaneously and meet at stable seams. Documentation can be written against the contract while the code is still being written, which is how this documentation set was produced.
- **Good:** Ownership boundaries turn integration failures into attributable bugs: the report, the schema, or the caller.
- **Good:** Independent authors cross-check each other. A documentation author must reconcile numbers (for example SLO budget arithmetic) with the code that computes them, which surfaces inconsistencies early.
- **Bad: contract defects propagate.** An error in the contract is copied faithfully into every component. The contract must be reviewed like code, and example values in it should be recomputed, not trusted.
- **Bad:** Up-front cost. Writing a good contract is real work and is the most important artifact in the process.
- **Bad:** Agents can still be wrong in ways the contract does not catch. A contract fixes shapes and names, not correctness. Tests, linting, the deterministic gate and a human review remain necessary; parallel construction does not replace them.
- **Neutral:** The contract is a *build* artifact. It is not shipped. What ships are the schemas, documented behaviour and tests it produced.

## Validation

- The integration pass runs the full test suite, linters and the end-to-end demo targets and compares the results with each agent's reported claims. A mismatch between a claim and a run is a defect in the report, not just in the code.
- Each agent's report lists what it could *not* verify (for example tools not present in the build sandbox), and the repository states the same limits in the relevant documents rather than implying validation that did not happen.
- How the agents, skills and hooks themselves work is documented in [agentic-workflow.md](../agentic-workflow.md).
