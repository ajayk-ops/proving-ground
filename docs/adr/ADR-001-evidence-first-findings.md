# ADR-001: Evidence-first findings (no evidence, no claim)

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [ADR-002](ADR-002-deterministic-core-llm-at-edges.md), [ADR-009](ADR-009-coverage-gated-grading.md), [evidence-model.md](../evidence-model.md)

## Context and problem statement

Posture and compliance tools usually compute a score from whatever they managed to find. When a check cannot run (the file is missing, the format is not parsed, the control lives somewhere the tool cannot see) the failure is easy to hide: the check is skipped, or it counts as a pass because no violation was reported. The result is perverse. **Reducing visibility raises the score.** Delete the Terraform plan and the Terraform findings vanish.

LLM assistants add a second failure mode. A model asked "is this service resilient?" produces fluent, confident assertions that carry no pointer to the line of configuration that supports them. A reviewer cannot tell "checked and fine" from "never checked".

Proving Ground exists to make resilience claims *checkable*. The data model has to make an unsupported claim impossible to express.

## Decision drivers

- A skeptical reviewer must be able to follow every `pass` or `fail` to a specific piece of a specific file.
- Removing or hiding evidence must never improve a result *silently*: if visibility drops, the report must say so.
- An LLM must not be able to manufacture a pass, deliberately or by accident.
- The mechanism should be simple enough to enforce in a few lines of model code and a table-driven test.

## Considered options

### Option 1: Violation-only reporting

A rule emits a finding only when it detects a violation. No finding means pass.

- Good: trivially simple; matches how most linters behave; easy to write rules.
- Bad: "no violation reported" conflates *compliant* with *not inspected*. Coverage is invisible. Scores rise as evidence disappears. This is the failure mode the project was created to avoid.

### Option 2: Evidence-gated tri-state findings (chosen)

A finding has status `pass`, `fail` or `open_question`. `pass` and `fail` are valid **only** with at least one evidence item. A rule declares which evidence kinds it `requires`; if none is available the engine emits `open_question` with a concrete question to answer.

- Good: separates "known good", "known bad" and "unknown". Unknowns are first-class, countable and listable. Deleting evidence lowers coverage and is visible as a new open question, instead of quietly raising the score.
- Bad: more machinery (an evidence inventory with hashes, line tracking, a `requires` declaration on every rule). First runs against a sparse repository are noisy.

### Option 3: LLM-judged findings with citations

A model reads the evidence and issues verdicts, citing what it relied on.

- Good: copes with messy, unstructured evidence such as READMEs and runbooks; flexible.
- Bad: not deterministic; citations can be fabricated or misread; the evidence itself becomes a prompt-injection channel into the gate; cost per run; no reproducibility for reviewers. See [ADR-002](ADR-002-deterministic-core-llm-at-edges.md).

### Option 4: Human attestation (questionnaire)

People answer "yes, we have a DR plan" in a form.

- Good: reaches facts no tool can see; familiar to auditors.
- Bad: unverifiable, subjective and stale the day after it is filled in. Attestation is how most unfounded resilience claims originate.

## Decision outcome

Chosen: **Option 2.** Option 4 is not discarded; it is re-expressed. The way to answer an `open_question` is to supply evidence the loaders can parse (a file, a plan, a rule file), not to edit the result.

An evidence item records the evidence kind, the path, the line when it can be determined, a bounded excerpt, and the sha256 of the file as listed in the report's `evidence_inventory`. The invariant "pass or fail requires at least one evidence item" is enforced in the model itself, so no rule author and no agent can bypass it by accident, and it is covered by tests.

For rules about *absence* (for example, "no container runs privileged") the cited evidence is the object that was inspected, not the text that is missing. The claim becomes "this container block, at this location, was inspected and the field is not set". The precise semantics are in [evidence-model.md](../evidence-model.md).

### Consequences

- **Good:** Scores are honest by construction. The `open_question` list doubles as a to-do list of what to evidence next. Reviewers can verify any finding by opening one file.
- **Good:** Agents are safely constrained: whatever a model says, it cannot create a `pass` without an evidence item that the deterministic loaders produced.
- **Bad:** The first assessment of a sparse repository is dominated by open questions and a low coverage figure. That is the correct message, but it is a less flattering first impression. [ADR-009](ADR-009-coverage-gated-grading.md) covers how it is reported.
- **Bad:** Choosing what to cite for absence-type rules involves judgement, and bad choices produce weak evidence. Table-driven rule tests with before/after fixtures are the control.
- **Bad (to manage):** Excerpts copy text out of the assessed files into reports. An excerpt of a line containing a credential must not echo the credential. Excerpt length is bounded; see [evidence-model.md](../evidence-model.md) for what the engine implements.

## Validation

- The invariant is a unit-tested constraint of the model, not a convention.
- The design property any scoring change must preserve: *deleting evidence never raises coverage, and every rule that stops being answerable is reported.* One honest caveat: a rule that was `fail` and loses its evidence becomes an `open_question`, so the *score* can rise while *coverage* falls. The controls are the coverage threshold for grading ([ADR-009](ADR-009-coverage-gated-grading.md)) and `pgctl diff`, which lists rules that newly became open under `new_open`. A pull-request gate should treat a non-empty `new_open` as a review trigger.
- The before/after example pair exercises both `fail` and `pass` paths, and the "after" example deliberately retains explained gaps rather than a perfect score.
