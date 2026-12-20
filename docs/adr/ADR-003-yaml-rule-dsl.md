# ADR-003: Declarative YAML rule DSL over Rego or Python-only rules

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [ADR-001](ADR-001-evidence-first-findings.md), [ADR-002](ADR-002-deterministic-core-llm-at-edges.md), [ADR-005](ADR-005-minimal-dependencies.md), [rules.md](../rules.md)

## Context and problem statement

The engine needs a way to express 45 or more checks across five pillars (Kubernetes, Terraform plan JSON, Prometheus rules, GitHub workflows, Dockerfile, `service.yaml`). The rule format decides who can write rules, how safely, and how inspectable they are. Three further requirements are specific to this project:

1. A rule must be able to say **"I cannot answer this"** (tri-state, per [ADR-001](ADR-001-evidence-first-findings.md)), not only "violation or not".
2. Every finding must point at evidence with a **line number when knowable**.
3. Rules will be **proposed by LLM agents** ([ADR-002](ADR-002-deterministic-core-llm-at-edges.md)). Accepting a rule must not mean accepting arbitrary code.

## Decision drivers

- Safety when the rule author is untrusted or automated.
- Inspectability: `pgctl rules list` and `rules explain` should work from data without executing anything.
- Dependency budget ([ADR-005](ADR-005-minimal-dependencies.md)): stdlib plus PyYAML.
- Enough expressiveness for real checks, including a handful that span resources.

## Considered options

### Option 1: Rego (OPA / Conftest)

Rego is a purpose-built policy language with a mature ecosystem: Conftest for config files, OPA and Gatekeeper for admission, `opa test` for unit tests, a large body of community policy.

- Good: far more expressive than anything this project would write; joins and set logic across resources are natural; battle-tested; reviewers in many organizations already know it; policy reuse.
- Good: if an organization already runs OPA or Conftest in CI, this is the right tool and they should keep using it.
- Bad here: adds a separate binary (or WASM runtime) to the toolchain and the supply chain, which conflicts with [ADR-005](ADR-005-minimal-dependencies.md).
- Bad here: the native model is "emit a violation". The evidence-gated tri-state (pass, fail, *cannot answer*) and per-finding evidence with sha256 and line numbers are possible but must be built by convention around Rego, not provided by it.
- Bad here: Rego is a real language. A proposed rule is a program, which raises the review burden for agent-authored contributions. It is learnable, but it is a barrier for casual contributors.

### Option 2: Rules as Python code only

Each rule is a Python function.

- Good: unlimited flexibility; zero extra dependencies; trivial to unit-test.
- Bad: rules are arbitrary code. Accepting a proposal means executing it. Hard to list or explain statically. Reviewers must read control flow to learn what a rule *checks*. Weakest option for LLM-authored contributions.

### Option 3: Declarative YAML DSL, with Python only for cross-resource checks (chosen)

A rule is data: id, title, pillar, severity, rationale, remediation, references, `requires` (evidence kinds), a selector on resource kind or type, and a predicate over dotted paths with `[*]` wildcards. Operators include `equals`, `exists`, `absent`, `gte`, `lte`, `in`, `matches`, `contains`, `any`, `all`, `not`. Checks that genuinely need to relate resources (for example "every Deployment has a matching PodDisruptionBudget and NetworkPolicy") are small Python functions.

An illustrative sketch (the authoritative syntax is in [rules.md](../rules.md)):

```yaml
# Illustrative only. See docs/rules.md for the real schema.
id: K8S-SEC-000          # not a real rule ID
title: Containers must not run privileged
pillar: security
severity: high
requires: [kubernetes]
selector: {kind: Deployment}
predicate:
  all: "spec.template.spec.containers[*]"
  where: {not: {equals: ["securityContext.privileged", true]}}
```

- Good: rules are data, so they can be schema-validated, listed, explained and diffed without being run. A rule proposal cannot execute code by construction.
- Good: tri-state and evidence are built into the evaluator once, not re-invented per rule.
- Good: no new dependency.
- Bad: we own a small interpreter and its semantics. Every new operator is a design decision and a maintenance commitment.
- Bad: limited expressiveness. Anything complex becomes Python, and the Python escape hatch must stay small or the benefit erodes.

### Option 4: CEL (Common Expression Language)

The language behind Kubernetes ValidatingAdmissionPolicy; compact and safe by design.

- Good: designed for embedding and untrusted expressions; growing ecosystem.
- Bad: no maintained, dependency-free implementation in Python's standard library. We would add a dependency or write one, and the result is still an expression language with no tri-state or evidence model.

## Decision outcome

Chosen: **Option 3.** The YAML DSL is not a claim that it is a better policy language than Rego. It is the smallest mechanism that satisfies the three project-specific requirements while keeping rules safe to accept from an agent.

### Consequences

- **Good:** Contributing a rule needs no Python for the common case. The rule file, a before/after fixture and a table-driven test are the whole change.
- **Good:** The schema can be validated in CI and by hooks, so a malformed or unsafe rule is rejected mechanically before any human reads it.
- **Bad:** We maintain an interpreter. Operator semantics (type coercion, missing paths, wildcard behaviour on empty lists) are exactly where bugs hide. These must be covered with table-driven tests, including the "missing path" cases that decide whether an answer is `fail`, `pass` or `open_question`.
- **Bad:** Rules are not portable to other engines as written. Because they are declarative, a mechanical export to Rego is plausible later; it is not a current feature.
- **Neutral:** `pgctl rules list|explain` is nearly free, because rules are data.

## Validation

What a reviewer should expect to find in `tests/test_engine_*.py` (the checks this decision depends on):

- A fixture that triggers each rule and one that satisfies it.
- Catalogue invariants: unique IDs matching the documented scheme, all five pillars covered, rationale, remediation and public references present on every rule, and an `open_question` with a concrete question whenever the required evidence is absent.
- Python-coded rules are an exception: they should be few, and each one should say in its docstring why the DSL could not express it.
