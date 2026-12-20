---
name: blameless-postmortem
description: "Produce a blameless postmortem from a chaos experiment result or incident notes, and lint it with `pgctl postmortem lint` (required sections, blame-free language, action items with owner and due date). Use after a game day, failed experiment, outage, or near miss."
when_to_use: "Triggers include \"write a postmortem\", \"incident review\", \"RCA\", \"what did we learn from the experiment\"."
argument-hint: "<experiment-result.json | notes-file>"
allowed-tools: Read Grep Glob Write Edit Bash(pgctl *)
---

# Blameless postmortem

The goal is organisational learning, not attribution. The artifact is a draft until a human reviews it.

## Steps
1. **Collect facts only from the input.** For an experiment result JSON run
   `pgctl postmortem new --from-experiment <result.json> --out docs/postmortems/<date>-<slug>.md`.
   Missing facts are written `UNKNOWN` with an action item to find out. Never invent times or numbers.
   Drills carry `"synthetic": true`; say so in the document header.
2. **Timeline** (UTC, one event per line, no adjectives). Include detection and mitigation times;
   compute *time to detect* and *time to mitigate* from them.
3. **Impact in numbers**: peak error ratio, duration, SLO budget consumed (use `pgctl slo budget`).
4. **Contributing factors**, not a single root cause. Use the "five whys" until you reach a system or
   process condition ([references/language-guide.md](references/language-guide.md)).
5. **What went well / where we got lucky / what we learned.** "Lucky" is a mandatory prompt: luck is an
   unmitigated risk.
6. **Action items**: every item has `type` (prevent | detect | mitigate | process), owner *role*, due date,
   priority, and a verification ("how will we know it worked?"). Prefer fixes that remove the possibility
   over reminders and training.
7. **Lint**: `pgctl postmortem lint <file>`; fix every violation; re-run until clean.
8. **Close the loop**: link each prevent/detect item to a rule, alert, runbook edit or experiment.

## Review checklist
- [ ] Reads fine to someone with no context, in 5 minutes.
- [ ] No names attached to mistakes; roles only. No "human error", "should have", "failed to".
- [ ] Customer/SLO impact stated even if zero ("no customer-facing impact; 1.8% of budget").
- [ ] Each action is specific, owned, dated, verifiable.
- [ ] Detection story: did an alert fire? When? Was it the right alert?
- [ ] States what is still unknown.
