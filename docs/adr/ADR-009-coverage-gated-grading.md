# ADR-009: Coverage-gated grading (why N/A beats a flattering number)

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [ADR-001](ADR-001-evidence-first-findings.md), [evidence-model.md](../evidence-model.md), [rules.md](../rules.md)

## Context and problem statement

[ADR-001](ADR-001-evidence-first-findings.md) lets a rule say "I cannot answer". The scoring model must then decide what an unanswered rule does to a grade. This is not a cosmetic choice. Consider an assessment in which only five rules had evidence, all five passed, and twenty could not be answered. "100 / A" is arithmetically defensible and practically a lie: it says nothing about the twenty things nobody looked at.

**How do we score honestly when most of the picture is missing?**

## Decision drivers

- A high grade must be earned by *breadth of evidence* as well as *absence of failure*.
- Providing evidence must be rewarded; hiding evidence must not be.
- Scores should stay simple enough to recompute by hand.
- CI must be able to gate on score, severity *and* coverage separately.

## Considered options

### Option 1: Score over answered rules only, no coverage

`score = weighted_pass / weighted_answered`.

- Good: simple; never penalizes unknowns.
- Bad: rewards a sparse repository. The five-of-twenty-five example scores 100.

### Option 2: Treat unanswered as fail

- Good: strongest incentive to supply evidence; impossible to game by omission.
- Bad: conflates *unknown* with *known bad*. Findings lists fill with "failures" that are really questions, which erodes trust in the failures that are real. A newly adopted tool would show a wall of red on day one, which discourages adoption.

### Option 3: Treat unanswered as pass

- Bad: indefensible. Visibility reduces risk on paper.

### Option 4: Score plus coverage, grade `N/A` below a coverage threshold (chosen)

Every pillar and the overall report publish a **score** and a **coverage** figure. A letter grade is issued only when coverage clears a threshold; below it the grade is `N/A`.

- Good: three honest states: a high grade with strong coverage, a mediocre grade with strong coverage, or *we don't know enough to grade*. Unknowns are not counted as failures, but they cannot produce a grade either.
- Bad: two numbers instead of one; users must understand coverage. The threshold is a judgment call.

## Decision outcome

Chosen: **Option 4**, as specified for `pgctl.report/v1`:

- Severity weights: critical 8, high 5, medium 3, low 1.
- Pillar score = `100 x weighted_pass / weighted_answered`. A pillar with no answered rules has score `null` and coverage 0.
- Overall score = weighted mean of the pillar scores over pillars that have at least one answered rule.
- Coverage = `answered / (answered + open_question)`.
- Grade, only when coverage is at least 60: A at 90 or above, B at 80, C at 70, D at 60, otherwise F. Coverage below 60 gives `N/A`.
- `pgctl assess --min-coverage N` lets CI fail a build on thin evidence, independently of `--fail-under` (score) and `--fail-on` (severity).

### Worked examples

**Weighted score.** A pillar has three high rules that pass (3 x 5 = 15), one critical that fails (8), and one medium that passes (3).

- weighted_pass = 15 + 3 = 18
- weighted_answered = 15 + 8 + 3 = 26
- score = 100 x 18 / 26 = 69.2

The single critical failure costs more than its share of the count, which is the intent: a 69 with a critical failure should not look like "mostly fine".

**Coverage.** Ten rules in scope, all medium. Six have evidence and pass, four are open questions.

- coverage = 6 / (6 + 4) = 60%
- score = 100 (all answered rules passed), grade = A, because coverage meets the threshold.

Now remove one piece of evidence, so five answered and five open:

- coverage = 5 / 10 = 50%
- grade = `N/A`. The score is still shown, but with a visible low-coverage marker, and no letter.

This is the property we want: **removing evidence lowers coverage, and low coverage removes the grade.**

**The loophole, stated plainly.** Suppose a critical rule fails and its evidence file is then deleted. The failure becomes an open question: the score rises, coverage falls. If coverage stays above the threshold, the grade can *improve*. The design does not make that impossible; it makes it *visible and gateable*:

- `pgctl diff BEFORE.json AFTER.json` reports `new_open`, the rules that are open in the later report and were not open in the earlier one. A pull-request gate should fail or demand review when `new_open` is non-empty.
- CI can pin a coverage floor close to the current baseline with `--min-coverage`, so thinning the evidence cannot go unnoticed.
- The deterministic report is the only input to either check, so no one can argue the gate out of it.

### Consequences

- **Good:** The headline can't be inflated by omission *silently*. The report tells the reader *how much* it knows, and evidence removal shows up in the diff.
- **Good:** `open-questions.md` is a ready-made list of what to evidence next; closing questions raises coverage and eventually earns a grade.
- **Good:** The "after" example demonstrates the point by keeping a small number of real, explained gaps rather than 100.
- **Bad:** The 60% threshold and the severity weights are policy, not physics. Another team may reasonably choose differently. They are constants in one module and appear in the report so they can be audited and challenged.
- **Bad:** Coverage is `answered / (answered + open)`; on its own it does not say *which* rules are open. Answering ten trivial rules can raise coverage while a critical one stays open. Mitigation: per-pillar coverage, the explicit `open-questions.md` list, and `--fail-on` for known failures. Severity-weighted coverage is a candidate refinement, not a current feature.
- **Neutral:** An `N/A` is a result with a message ("provide evidence for these questions"), not an error. The CLI exit code is controlled by the explicit gate flags.

## Validation

- Scoring is table-driven: inputs of (status, severity) lists and the expected pillar score, coverage and grade, including the `N/A` boundary at 59 and 60 percent.
- The invariant worth testing as a property over the example fixtures is "removing evidence never increases coverage, and every newly open rule is listed by `diff`". The invariant "removing evidence never increases the score" is *false* by design and must not be asserted.
