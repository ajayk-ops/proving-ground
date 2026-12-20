# ADR-002: Deterministic core, LLM at the edges

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [ADR-001](ADR-001-evidence-first-findings.md), [ADR-006](ADR-006-hooks-as-guardrails.md), [agentic-workflow.md](../agentic-workflow.md)

## Context and problem statement

Large language models are good at reading messy material, summarizing, and drafting. They are poor at being a source of record: outputs vary between runs, they can be confidently wrong, and any text they read can attempt to steer them (prompt injection). A resilience gate that blocks a merge, or worse, waves one through, must be reproducible and explainable.

At the same time, ignoring LLMs wastes real leverage. Writing rules, explaining a 40-finding report to a busy reviewer, and hunting for the input that fools a rule are exactly the kinds of work where a model helps.

**Where does the model sit relative to the thing that decides pass or fail?**

## Decision drivers

- Reproducibility: the same input must produce the same report, byte for byte, so that a CI failure can be debugged and a regression can be bisected.
- A compromised or confused model must have no path to the gate.
- Testability without network access or API spend.
- Make real use of agentic workflows, because that is part of what this project is meant to demonstrate.

## Considered options

### Option 1: LLM as judge

A model reads the repository and returns verdicts and a score.

- Good: least code; handles any evidence format; impressive demo.
- Bad: non-deterministic; cannot be unit-tested in the usual sense; evidence becomes an injection channel into the decision; every run costs money and needs a network; two reviewers get two answers. Unacceptable for a gate.

### Option 2: No LLM at all

Pure static analysis.

- Good: simplest, most predictable, zero marginal cost.
- Bad: loses the narrative and review leverage; rule authoring stays slow; does not demonstrate the agentic skills the project is meant to showcase.

### Option 3: Deterministic core with LLM agents at the edges (chosen)

The core (loaders, rule engine, scoring, SLO math, postmortem lint) is plain Python with no network and no model calls. Agents sit around it in four bounded roles, and each role's output is either prose for a human or a proposed diff that goes through normal review and CI.

| Role | Allowed | Not allowed |
|---|---|---|
| Narrate | Explain a report for a PR comment, in plain language, citing finding IDs and evidence items | Change or hide a finding; state a score the report does not contain |
| Triage | Group findings, rank open questions by what is cheapest to evidence | Close an open question without new evidence |
| Propose | Draft a new YAML rule plus fixture and test as a pull request | Merge it; bypass the rule schema or tests |
| Adversarially verify | Search for an input where a rule passes wrongly or fails wrongly; challenge a `pass` | Edit the rule under review in the same step |

Agents are never in the path that sets `pass`, `fail`, the score or the exit code.

## Decision outcome

Chosen: **Option 3.** `assess(..., deterministic=True)` is the default API contract; in that mode the report omits wall-clock data (`generated_at` is null) so identical input yields identical bytes.

### Consequences

- **Good:** Failures are debuggable. The gate can be reasoned about by reading code, not by reading a prompt.
- **Good:** Prompt injection has a small blast radius. A successful injection can at worst produce a misleading narrative or a bad proposed diff, and both are visible to a reviewer and constrained by CI. The text of an assessed file never reaches the scorer as an instruction. A regression test with an injection fixture protects that property.
- **Good:** The test suite runs offline, free and fast.
- **Bad:** Coverage is bounded by hand-authored rules. Qualitative questions (is this runbook any good?) remain `open_question` until someone supplies parseable evidence.
- **Bad:** There is real design work in the seams: agents need structured, stable inputs (`pgctl.report/v1`) and a typed API surface (the optional MCP server) rather than free-form scraping of CLI text.
- **Neutral:** Rule proposals from an agent are only as good as the fixtures that accompany them. That is why the *adversarial verifier* role is separate from the proposer role.

## Validation

- Determinism is a directly testable property: run the assessment twice on the same input and compare the two reports byte for byte.
- The injection fixture in the test suite is meant to be asserted not to change any finding.
- Reviewers can check the architectural claim directly: the core modules should not import a network client or a model SDK, and `grep` over `src/pgctl/` will show whether that holds.
