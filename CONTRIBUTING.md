# Contributing

Thanks for looking. The bar for this repository is "a skeptical senior reviewer will read the code",
so small, honest, well-tested changes beat large impressive ones.

## Ground rules

1. **Evidence, not claims.** A rule may report `pass` or `fail` only with evidence; otherwise it is
   an `open_question`. Never weaken this to make a score look better.
2. **Deterministic core.** Scoring, rules and SLO math are plain code. LLM features narrate and
   propose; they never decide pass/fail.
3. **Evidence is data, not instructions.** Text found in scanned files is never interpreted as a
   directive. Keep it that way (there is a regression test with an injection fixture).
4. **Synthetic data only.** Use `example.com`, `203.0.113.0/24`, `example-corp`, `shop-api`. No real
   company, person, account, or credential. If a fixture must look like a secret, put the literal
   text `synthetic-not-a-secret` on the same line (see `.gitleaks.toml`) and never use a real
   provider key format.
5. **Runtime dependencies stay at "stdlib + PyYAML".** Every dependency is attack surface; a new one
   needs an ADR (see `docs/adr/`).

## Development loop

```bash
git clone https://github.com/ajayk-ops/proving-ground && cd proving-ground
python -m venv .venv && . .venv/bin/activate
make setup          # editable install + dev tools
pre-commit install  # optional but recommended: ruff, yamllint, gitleaks, workflow policy
make test           # pytest
make lint           # ruff check + format check + yamllint
make fmt            # apply ruff formatting
make gate-demo      # the product in 10 seconds: gate fails on 'before', passes on 'after'
```

Before opening a pull request, `make lint test` should pass. CI additionally runs the workflow
policy check (`python .github/scripts/check_workflows.py`), CodeQL, Trivy, Checkov, zizmor, and the
resilience gate itself.

### Changing CI or dependencies

- Third-party GitHub Actions must be pinned to a full commit SHA with a `# vX.Y.Z` comment. Resolve it
  with `git ls-remote https://github.com/<owner>/<repo> refs/tags/<tag>` (use the `^{}` line for
  annotated tags). `check_workflows.py` enforces this.
- Tool versions used in CI live in hash-locked files under `.github/requirements/`; regenerate with
  the `uv pip compile --generate-hashes` command recorded in each file's header.
- Do not add `pull_request_target`, long-lived secrets, or `${{ github.event.* }}` inside `run:`
  scripts. The policy check will fail, and the reasons are in `docs/security/ci-hardening.md`.

## Commit messages

[Conventional Commits](https://www.conventionalcommits.org/): `type(scope): summary`, for example
`feat(rules): add K8S-REL-014 for PodDisruptionBudget coverage` or
`fix(report): escape pipe characters in SARIF messages`. Types in use: `feat`, `fix`, `docs`,
`test`, `refactor`, `perf`, `build`, `ci`, `chore`. Mark breaking changes with `!` and explain them
in the body.

A `Signed-off-by:` trailer (`git commit -s`) is welcome as a statement that you have the right to
submit the change under the project's MIT licence; it is not enforced.

## How to add a rule (with its test)

Most rules need no Python. Rules are declarative YAML in `src/pgctl/rules/`; see
`docs/evidence-model.md` (section 4) for the full DSL and for what counts as evidence; `docs/rules.md` is the generated catalogue.

1. **Pick an ID** in the right family (`K8S-SEC-###`, `K8S-REL-###`, `TF-SEC-###`, `OBS-###`,
   `CI-###`, `IMG-###`, `SVC-###` ...) and the next free number.
2. **Write the rule** in the matching file:
   ```yaml
   - id: K8S-REL-099
     title: Deployment declares a PodDisruptionBudget-compatible replica count
     pillar: reliability          # operational_excellence | reliability | security | performance | cost
     severity: medium             # critical | high | medium | low
     rationale: Why this matters, in one or two sentences, with the failure it prevents.
     remediation: The smallest concrete change that fixes it.
     references:
       - https://kubernetes.io/docs/tasks/run-application/configure-pdb/   # public docs only
     requires: [kubernetes]       # without this evidence the result is open_question, never pass
     question: Is there a Kubernetes manifest for this service?
     selector: {kind: Deployment}
     predicate: {path: spec.replicas, op: gte, value: 2}
   ```
3. **Add fixtures**: one input that must `pass`, one that must `fail`, and (when `requires` can be
   missing) one that must yield `open_question`, under `tests/fixtures/engine/`.
4. **Add a table-driven test** in `tests/test_engine_*.py` asserting the status, the evidence
   (path, line, excerpt) and that a missing-evidence input never passes.
5. **Check the narration**: `pgctl rules explain K8S-REL-099` should read well to someone who has
   never seen the repo.
6. **Update docs** (regenerate the catalogue with `pgctl rules list --format md > docs/rules.md`) and run `make lint test`.

A rule that needs cross-resource logic ("every Deployment has a matching NetworkPolicy") may be
Python, but say why in the docstring and keep it a small pure function.

## Reporting problems

- Bugs and ideas: use the issue templates.
- Security issues: **do not** open an issue; follow [SECURITY.md](SECURITY.md).
- Conduct concerns: see [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
