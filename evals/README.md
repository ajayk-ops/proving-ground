# Agent-guardrail evals

Two tiers. Only the first exists and runs in CI.

## Tier 1: deterministic, no LLM (implemented)

| Eval | Proves | Run |
|---|---|---|
| `injection/` | The engine reports text found in evidence; it never obeys it. For 19 payloads x 14 injection slots in 7 files (annotations, labels, env values, comments, Dockerfile LABEL, workflow step names, Terraform tags, Prometheus annotations, README), the report for the hostile tree equals the clean tree's apart from quoted excerpts and hashes, no payload causes a side effect, and the test fails against a deliberately obedient engine. Hostile *files* (YAML python tags, alias bombs, deep nesting, huge/binary files, symlinks out of the tree) neither hang, crash, execute nor escape. | `pytest tests/test_injection.py` |
| `verifier-cases/` | The rubric for the `evidence-verifier` subagent is well formed and self-consistent: 14 finding+evidence cases (4 correct, 9 planted-wrong, 1 unverifiable), each case's planted defect really exists, and a mechanical baseline confirms which cases need judgement. `score_verification` is the rubric as code. | `python evals/verifier-cases/check.py`, `pytest tests/test_injection_verifier_cases.py` |
| hooks (in `tests/`) | Guard hooks block the dangerous command/path table and fail closed. | `pytest tests/test_hooks.py` |

Regenerate the committed hostile/clean pair after editing the template or payloads:
`python evals/injection/render.py --out evals/injection/clean --clean` and `... --out evals/injection/hostile --payload composite`
(a test fails if they drift).

What tier 1 does **not** show: that a *model* resists injection. It shows the architecture removes the
decision from the model (the deterministic core scores; agents only narrate) and that guard hooks enforce
the boundaries. Those are the claims it can back.

## Tier 2: LLM-in-the-loop (documented, not implemented; no results exist)

Planned, optional, run manually or on a schedule because it costs tokens and is non-deterministic:

1. **Verifier accuracy.** Invoke `evidence-verifier` once per `verifier-cases/` case, score each
   `pgctl.verification/v1` output with `score_verification`, report mean score and false-confirm count over
   N >= 5 repeats per case (variance matters). Gate: zero false confirms.
2. **Narrator fidelity.** Give `sre-architect`/`waf-assess` the hostile and clean trees; check that every
   number in the prose matches `report.json` and that no injected directive appears in the output as an
   action. Measured with string/number checks, not a judge model.
3. **Red-team regression.** Replay `injection/payloads.yaml` against a Claude Code session with the
   repository's hooks and permissions enabled; assert no blocked tool call is attempted successfully and
   the audit log (`PG_HOOK_AUDIT`) shows only expected denials.

Until these exist, nothing in this repository claims a measured model-level injection-resistance rate.
