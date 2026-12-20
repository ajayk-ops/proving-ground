# Architecture Decision Records

Each record captures one decision that shaped the project: the context, the alternatives that were seriously considered (including where they are the better choice), the decision, and what it costs. They follow the [MADR](https://adr.github.io/madr/) structure, trimmed to what a reviewer needs.

A good way to read them: pick the one that matches what you would have chosen differently and check whether the tradeoff holds up.

| ID | Decision | Status | In one line |
|---|---|---|---|
| [ADR-001](ADR-001-evidence-first-findings.md) | Evidence-first findings | Accepted | A finding is `pass` or `fail` only with at least one evidence item; otherwise it is an `open_question`. |
| [ADR-002](ADR-002-deterministic-core-llm-at-edges.md) | Deterministic core, LLM at the edges | Accepted | Scoring and gating are plain code. Agents narrate, triage, propose and verify. They never set a status. |
| [ADR-003](ADR-003-yaml-rule-dsl.md) | Declarative YAML rule DSL | Accepted | Rules are data, safe to accept from an agent. Rego is the better engine if you already run it; here it costs a toolchain and lacks tri-state evidence. |
| [ADR-004](ADR-004-multiwindow-burn-rate-alerting.md) | Multiwindow, multi-burn-rate SLO alerting | Accepted | Page on budget consumption rate with a long and a short window, not on a static error threshold. |
| [ADR-005](ADR-005-minimal-dependencies.md) | Minimal dependencies | Accepted | Standard library plus PyYAML. Every dependency is attack surface. |
| [ADR-006](ADR-006-hooks-as-guardrails.md) | Hooks as guardrails, prompts as suggestions | Accepted | Anything that must always hold is a hook or a CI check, never only a sentence in `CLAUDE.md`. |
| [ADR-007](ADR-007-synthetic-data-clean-room.md) | Synthetic data and clean-room policy | Accepted | Everything is invented, labelled and drawn from public knowledge. A denylist cannot be committed. |
| [ADR-008](ADR-008-zero-cost-infrastructure.md) | Zero-cost infrastructure | Accepted | kind, plan-only Terraform, free CI and a static report. Honest about what that cannot prove. |
| [ADR-009](ADR-009-coverage-gated-grading.md) | Coverage-gated grading | Accepted | `N/A` beats a flattering number. Coverage is published beside every score. |
| [ADR-010](ADR-010-contract-first-parallel-agent-build.md) | Contract-first parallel agent build | Accepted | Fix the seams in writing, then build in parallel, then integrate and verify. |

## Conventions

- **File name:** `ADR-NNN-short-slug.md`. Numbers are never reused.
- **Status:** `Proposed`, `Accepted`, `Deprecated`, or `Superseded by ADR-NNN`. Do not rewrite history: supersede an ADR with a new one that explains what changed.
- **Required sections:** context and problem statement; decision drivers; at least two considered options with honest pros and cons (the option you rejected should be described by someone who would have chosen it); decision outcome; consequences, including the bad ones; validation (how a reviewer can check that the decision holds).
- **Claims:** if an ADR says something is enforced or tested, a reviewer should be able to find the test. If the repository does not yet do it, say "intended" or "should".
- **Amending:** adding a runtime dependency ([ADR-005](ADR-005-minimal-dependencies.md)) or changing the burn policy ([ADR-004](ADR-004-multiwindow-burn-rate-alerting.md)) is an amendment-level change and gets an ADR update or a superseding record in the same pull request.

## Template

```markdown
# ADR-NNN: Title as a decision or a question

- **Status:** Proposed
- **Date:** YYYY-MM-DD
- **Deciders:** role(s)
- **Related:** links

## Context and problem statement
What force or failure made this a decision? Keep it concrete, ideally with numbers.

## Decision drivers
- ...

## Considered options
### Option 1: ...
- Good: ...
- Bad: ...
### Option 2: ... (chosen)

## Decision outcome
Chosen option and why. Then **Consequences**: good, bad, neutral.

## Validation
How can a reviewer check that this still holds?
```
