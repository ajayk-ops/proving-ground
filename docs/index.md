# Documentation map

Proving Ground is an evidence-grounded resilience engineering toolkit: *declare* what a service promises, *assess* whether its configuration evidences it, *attack* it with controlled faults, *measure* the cost in error budget, *learn* in writing, and *gate* the next change on all of it. The tagline is the test: **don't claim resilience. Prove it.**

All services, organizations and incidents in these documents are fictional ([ADR-007](adr/ADR-007-synthetic-data-clean-room.md)).

## If you are evaluating this repository

You have limited time. Three reading orders, each ending at a decision about how much to trust the rest.

### 5 minutes: what is it and is it real?

1. [README](../README.md): what it does and how to run it.
2. [Architecture, sections 1, 2 and 8](architecture.md): the loop, the design principles, and the *honest limits* ("what this is not").
3. Run the demo: `make gate-demo`. The "before" example fails the gate, the "after" example passes it, and `pgctl diff` shows what changed. The "after" example does not score 100: its remaining gaps are deliberate and explained.

What to look for: does the project say what it cannot do, and does it show its work?

### 30 minutes: is the thinking sound?

1. [Architecture](architecture.md): diagrams, trust boundaries, failure modes of the tool itself.
2. [ADR-001](adr/ADR-001-evidence-first-findings.md) and [ADR-009](adr/ADR-009-coverage-gated-grading.md): how a score stays honest. Note the stated loophole and its mitigation.
3. [ADR-004](adr/ADR-004-multiwindow-burn-rate-alerting.md): SLO alerting with the arithmetic shown. Recompute any row.
4. [Sample postmortem](postmortems/2026-01-15-pod-kill-checkout.md): a worked, systems-focused incident review with budget math derived two independent ways and reconciled with the source data.
5. [SLO burn runbook](runbooks/slo-burn.md): what a page-level alert triggers.
6. [ADR-002](adr/ADR-002-deterministic-core-llm-at-edges.md) and [agentic workflow](agentic-workflow.md): where the LLM agents sit, and what they are not allowed to do.

What to look for: tradeoffs stated honestly, numbers that reconcile, and decisions with rejected alternatives that are described fairly.

### Deep review (half a day)

1. Code: `src/pgctl/` (engine, scoring, SLO math, postmortem lint). Check the claims in [ADR-001](adr/ADR-001-evidence-first-findings.md), [ADR-002](adr/ADR-002-deterministic-core-llm-at-edges.md) and [ADR-005](adr/ADR-005-minimal-dependencies.md) against it.
2. Tests: `make test`; look at the injection fixture and the table-driven scoring tests.
3. [Security documentation](security/) and [SECURITY.md](../SECURITY.md): threat model, supply-chain controls.
4. [DR tiering](dr/tiering.md), [DR test plan](dr/dr-test-plan.md) and the [storage failover runbook](runbooks/regional-outage-storage-failover.md): vendor-sensitive content, hedged and cited. Open the cited Microsoft Learn pages and check.
5. [Rules](rules.md), [evidence model](evidence-model.md), [SLO math](slo-math.md), [redundancy advisor](redundancy-advisor.md).
6. [ADR-010](adr/ADR-010-contract-first-parallel-agent-build.md): how the repository itself was built with parallel agents, and what that does and does not guarantee.

## Document map

### Design and decisions

| Document | What it is |
|---|---|
| [architecture.md](architecture.md) | The loop, component and data-flow diagrams, trust boundaries, deployment views, data contracts, failure modes, honest limits |
| [adr/README.md](adr/README.md) | Index of the ten architecture decision records and the conventions for writing one |
| [agentic-workflow.md](agentic-workflow.md) | How Claude agents, skills, hooks and the MCP server are used, and what they may and may not do |

### Engine reference

| Document | What it is |
|---|---|
| [rules.md](rules.md) | The generated rule catalogue (the rule DSL lives in [evidence-model.md](evidence-model.md#4-the-rule-dsl)) |
| [evidence-model.md](evidence-model.md) | What counts as evidence, how it is recorded, how `open_question` arises |
| [slo-math.md](slo-math.md) | Error budget, burn rate and multiwindow alert math as implemented |
| [redundancy-advisor.md](redundancy-advisor.md) | The storage redundancy catalogue and advisor |

### Reliability practice

| Document | What it is |
|---|---|
| [slo/shop-api-slo-spec.md](slo/shop-api-slo-spec.md) | SLO spec for the fictional `shop-api`: journeys, SLIs, objectives, budget policy, alert policy, ownership |
| [runbooks/README.md](runbooks/README.md) | Runbook format and index |
| [runbooks/slo-burn.md](runbooks/slo-burn.md) | Page-level SLO burn: triage tree, queries, mitigation ladder, rollback rules, comms template |
| [runbooks/pod-crashloop.md](runbooks/pod-crashloop.md) | Crash-looping pods: evidence first, exit-code decision tree |
| [runbooks/certificate-expiry.md](runbooks/certificate-expiry.md) | Certificate expiry and why server-side SLIs cannot see it |
| [runbooks/node-pressure.md](runbooks/node-pressure.md) | Node memory, disk and PID pressure: drain through the eviction path, never delete pods by hand |
| [runbooks/regional-outage-storage-failover.md](runbooks/regional-outage-storage-failover.md) | A decision runbook for geo-redundant storage failover, with data-loss implications and hedged vendor behaviour |
| [postmortems/2026-01-15-pod-kill-checkout.md](postmortems/2026-01-15-pod-kill-checkout.md) | Worked sample postmortem from a synthetic chaos experiment |

### Disaster recovery

| Document | What it is |
|---|---|
| [dr/tiering.md](dr/tiering.md) | Tier 0 to 3 model: RPO and RTO, design patterns, Azure primitives (conceptual), test cadence, evidence per tier |
| [dr/dr-test-plan.md](dr/dr-test-plan.md) | A DR exercise plan template with success criteria |

### Security

| Document | What it is |
|---|---|
| [security/](security/) | Threat model and supply-chain documentation |
| [SECURITY.md](../SECURITY.md) | Vulnerability reporting and security policy |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | How to contribute, including the hard rules for security-sensitive code |

## Claims and where to check them

| Claim | Where to verify |
|---|---|
| "No evidence, no claim": a pass or fail needs evidence | [ADR-001](adr/ADR-001-evidence-first-findings.md); tests in `tests/test_engine_*.py` |
| Scores carry coverage and can be `N/A` | [ADR-009](adr/ADR-009-coverage-gated-grading.md); `pgctl assess --min-coverage` |
| The core is deterministic and has no network access | [ADR-002](adr/ADR-002-deterministic-core-llm-at-edges.md); `grep` the imports in `src/pgctl/` |
| Prompt injection in evidence cannot change a finding | [Architecture, section 4](architecture.md#4-trust-boundaries); injection fixture in `tests/test_injection*.py` |
| One runtime dependency | [ADR-005](adr/ADR-005-minimal-dependencies.md); `pyproject.toml` |
| The demo "after" state is better but not perfect | `make gate-demo` and `pgctl diff` |
| SLO alert arithmetic is correct | [ADR-004](adr/ADR-004-multiwindow-burn-rate-alerting.md) and [SLO spec](slo/shop-api-slo-spec.md): recompute |
| Runbooks and DR documents do not invent vendor behaviour | Cited Microsoft Learn pages in [the failover runbook](runbooks/regional-outage-storage-failover.md) and [DR tiering](dr/tiering.md); items tagged **[verify]** are called out |

## Conventions

- Dates are ISO 8601; times in runbooks and postmortems are UTC.
- People appear as roles (`team-checkout`, `platform-team`, "incident commander"). Never names.
- Commands that need a cluster say so. Statements about vendor behaviour cite the vendor's documentation and are hedged where behaviour depends on version, region or SKU.
- If a document says "intended" or "should", the repository does not yet enforce it. If it says "enforced" or "tested", you should be able to find the test.
