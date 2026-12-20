# Controls matrix

One row per security control: where it lives, what evidence exists today, and an honest status.
Written to be checked, not admired. If a row's evidence cannot be reproduced from the repository,
treat the row as wrong and open an issue.

> **Banner: no workflow has run on GitHub yet.** Every status below is about what has been
> demonstrated *before the first push*, using the same commands CI will run, on one Linux machine.
> "Local evidence" is the date-stamped result of those runs (2026-12-19). Nothing here is a
> certification, and the SSDF references are a navigation aid, not a compliance claim.

## Status labels

| Label | Meaning | What it does **not** mean |
| ----- | ------- | ------------------------- |
| `verified in CI` | Enforced by a deterministic check that is part of the CI pipeline (a pytest test, a lint, the workflow policy checker) **and** that was executed, passing, with the same command. It needs no GitHub infrastructure, so a regression turns CI red. | That it has run on a GitHub runner. The first push may still surface environment differences (for example Python 3.11 or 3.12 resolution). |
| `configured, runs on first push` | The step, setting file or workflow exists and was syntax-checked (actionlint, zizmor, YAML parse, policy checker), but the behaviour depends on GitHub infrastructure (OIDC, Sigstore, code scanning, Pages, Dependabot, a hosted runner) or an external service, so it has not been exercised end to end. "Local evidence" says what *was* run offline. | That it works. Treat as unproven. |
| `documented only` | A recommendation, manual repository setting or accepted gap. No file in the repository enforces it. | That it is unimportant; several of these are the highest-value controls (branch protection). |

A control that is partly automated is split across rows rather than given the better label.

## 1. Source and review (NIST SSDF PO.5, PS.1)

| Control | Where | Local evidence | Status |
| ------- | ----- | -------------- | ------ |
| Secret scanning allowlist cannot silently widen | `.gitleaks.toml` (AND-condition with `targetRules`), `.github/scripts/gitleaks_canary.sh` | Canary passes on the real config and fails on an OR-config and on a no-allowlist config; `test_gitleaks_allowlist_demands_path_and_marker`, `test_gitleaks_canary_passes_and_detects_a_broken_allowlist` | `verified in CI` (test skips if gitleaks is absent from the runner; CI installs it) |
| Secret scanning of history and tree | `security.yml` gitleaks job; pre-commit hook | gitleaks 8.30.1 over the tree: 0 findings | `configured, runs on first push` |
| Push protection and secret scanning (GitHub-side) | Repository setting | none | `documented only` |
| Code ownership of sensitive paths | `.github/CODEOWNERS` (workflows, action, security docs, hooks) | File present | `documented only` (a ruleset must require code-owner review for the file to enforce anything) |
| Branch ruleset: PR required, status checks, no force-push | Repository setting | none | `documented only` |
| Signed commits | Not required | none | `documented only` (accepted gap) |
| Private vulnerability reporting | `SECURITY.md` points to it | Policy text written | `documented only` (the setting must be enabled) |
| Pre-commit hooks pinned by commit SHA | `.pre-commit-config.yaml` | `test_pre_commit_revs_are_full_commit_shas` | `verified in CI` |

## 2. Workflow hardening (OWASP CI/CD Top 10; SSDF PO.5, PS.1)

| Control | Where | Local evidence | Status |
| ------- | ----- | -------------- | ------ |
| Third-party actions pinned to a full SHA with a tag comment | all workflows, `action.yml` | `PIN001/PIN002`; `test_every_third_party_use_is_sha_pinned_with_tag_comment` | `verified in CI` |
| Least-privilege token (no top-level write, per-job grants) | all workflows | `PERM001/PERM002`; `test_repository_workflows_satisfy_policy` | `verified in CI` |
| No `pull_request_target` / unsafe `workflow_run` checkout | all workflows | `TRIG001` and its mutation test | `verified in CI` |
| No expression injection into `run:` | all workflows, `action.yml` | `INJ001` and mutation tests, composite-action test | `verified in CI` |
| No stored secrets (only `GITHUB_TOKEN` and OIDC) | all workflows | `SEC001`; no secret-shaped strings in tree | `verified in CI` |
| `persist-credentials: false` on checkout | all workflows | `CHK001` | `verified in CI` |
| No Actions cache; `cache-mode: none` | all workflows | `CACHE001/CACHE002` | `verified in CI` (the `cache-mode` key is GitHub-side behaviour; its effect is `configured`) |
| Pinned runner image, job timeouts, concurrency groups | all workflows | `RUN001`, `TMO001`, `CON001` | `verified in CI` |
| The policy checker itself catches regressions | `tests/test_workflows.py` mutation tests (each rule fires on a bad workflow) | 57 tests (the gitleaks canary test skips where gitleaks is not installed) | `verified in CI` |
| Workflow lint (actionlint + shellcheck) | `ci.yml` lint job | actionlint 1.7.12: clean | `configured, runs on first push` |
| Workflow security audit (zizmor, fails on any finding) | `security.yml` zizmor job, `.github/zizmor.yml` | zizmor 1.33.1 offline, auditor persona: no findings; 1 reviewed inline ignore (`dangerous-triggers` on the disabled-by-default review workflow). Online audits not run | `configured, runs on first push` |
| Runner egress **observation** (harden-runner, audit mode) | first step of every job | `HRD001` checks presence only | `configured, runs on first push` |
| Runner egress **blocking** | not enabled | needs an allowed-endpoints list from real runs | `documented only` |
| Dependabot for actions, pip (two locations), Docker, Terraform; 7-day cooldown | `.github/dependabot.yml` | `test_dependabot_covers_every_ecosystem_weekly` checks the file; Dependabot has not run | `configured, runs on first push` |
| Actions policy: SHA-pinning required, fork-PR approval, read-only default token | Repository settings | none | `documented only` |

## 3. Dependencies and supply chain (SSDF PW.4, PS.3, RV.1)

| Control | Where | Local evidence | Status |
| ------- | ----- | -------------- | ------ |
| One runtime dependency (PyYAML) | `pyproject.toml`, ADR-005 | `test_runtime_dependencies_are_minimal` | `verified in CI` |
| Every CI tool pin carries hashes | `.github/requirements/*.txt` | `test_lock_files_pin_every_requirement_with_hashes` | `verified in CI` |
| Hash-enforced install (`--require-hashes --no-deps`) | `ci.yml`, `security.yml`, `release.yml`, `pages.yml` | Succeeded and `pip check` clean for `ci-tools.txt` and `ci-checkov.txt` on Python 3.13 only | `configured, runs on first push` (3.11 and 3.12 untested) |
| Third-party binaries verified by committed SHA-256 | gitleaks, actionlint downloads in workflows | Digests copied from upstream checksum files; the download step has not run in CI | `configured, runs on first push` |
| Known-vulnerability audit of Python tooling | `security.yml` pip-audit job (all four lock files) | pip-audit clean on `runtime.txt` and `ci-tools.txt`; `ci-checkov.txt` and `ci-zizmor.txt` not audited locally | `configured, runs on first push` |
| Dependency review on pull requests (high severity fails) | `security.yml` | none (needs the dependency graph and a PR) | `configured, runs on first push` |
| Wait-before-adopt (7 days) for pins | Dependabot `cooldown`, dated `--exclude-newer` for locks, manual rule for actions | Pin dates recorded in [supply-chain.md](supply-chain.md) | `configured, runs on first push` (manual for new pins) |
| Trivy filesystem, config and secret scan | `security.yml` | Local Trivy 0.70.0: infra config clean at HIGH/CRITICAL; secrets clean; vulnerability database host blocked, so vulnerability scanning **not exercised** | `configured, runs on first push` |

## 4. Static analysis and tests (SSDF PW.5, PW.7, PW.8)

| Control | Where | Local evidence | Status |
| ------- | ----- | -------------- | ------ |
| Lint and format gate | `ci.yml`, pre-commit (ruff) | Clean on the files this work owns; whole-repo result is not asserted here | `verified in CI` for owned files, otherwise `configured, runs on first push` |
| YAML lint | `.yamllint.yaml`, pre-commit, `ci.yml` | See "Verification" in the delivery report | `configured, runs on first push` |
| CodeQL (`python`, `actions`, `security-extended`) | `security.yml` | none (hosted analysis) | `configured, runs on first push` |
| Checkov (Terraform, Kubernetes, Dockerfile, Actions) | `security.yml`, `.github/checkov.yaml` | Checkov 3.4.14 locally: Terraform, Dockerfile and Actions clean; 1 failing check at the time (`CKV2_K8S_6`, no NetworkPolicy for `infra/chaos/loadgen-job.yaml`; a NetworkPolicy was added afterwards, not re-scanned); 9 checks skipped globally with written reasons in `.github/checkov.yaml` (2 Kubernetes, 7 Azure; see [security-posture.md](security-posture.md)) | `configured, runs on first push` (re-scan on first CI run) |
| Test matrix (Python 3.11, 3.12, 3.13) | `ci.yml` | Security-relevant suites pass locally: workflows, hooks, MCP confinement, injection | `configured, runs on first push` |
| Prompt-injection regression (engine ignores embedded instructions) | `tests/test_injection.py`, `evals/injection/` | 71 cases passed | `verified in CI` |
| Hook tripwires and path guard | `.claude/hooks/*`, `tests/test_hooks.py`, `tests/test_hooks_aux.py` | Passed locally with the MCP confinement tests (about 300 tests together) | `verified in CI` |
| MCP path confinement | `src/pgctl_mcp/confine.py`, `tests/test_mcp_confine.py` | Passed locally; CI installs no `mcp` extra, so tests that need the SDK must skip | `verified in CI` for confinement logic |

## 5. Release integrity (SSDF PS.2, PS.3, PW.6)

| Control | Where | Local evidence | Status |
| ------- | ----- | -------------- | ------ |
| Release only from a commit on `main`, tag equals package version | `release.yml` build job | none | `configured, runs on first push` |
| Reproducible wheel and sdist (built twice, digests compared) | `ci.yml` build job, `release.yml` | Two local builds with a fixed `SOURCE_DATE_EPOCH` gave identical SHA-256 (README stubbed because it did not exist yet) | `configured, runs on first push` |
| SBOM (CycloneDX 1.6) from a clean virtualenv | `release.yml` | Generated and schema-validated locally | `configured, runs on first push` |
| Checksums re-verified between jobs | `release.yml` | none | `configured, runs on first push` |
| Keyless signature (cosign, Sigstore) | `release.yml` sign-and-attest job | none (needs GitHub OIDC) | `configured, runs on first push` |
| Build-provenance attestation | `release.yml` | none (needs GitHub attestation service) | `configured, runs on first push` |
| PyPI trusted publishing, off unless `PYPI_PUBLISH=true`, `pypi` environment | `release.yml` | `test_release_pypi_job_is_gated_and_token_free` | `verified in CI` for the gating; the publish itself is `configured, runs on first push` |
| SLSA Build L3 | n/a | n/a | `documented only` (explicitly **not claimed**) |
| Immutable releases, tag ruleset | Repository settings | none | `documented only` |

## 6. Resilience Gate and published outputs (SSDF PW.9)

| Control | Where | Local evidence | Status |
| ------- | ----- | -------------- | ------ |
| Gate script cannot be driven by scanned content (escaping, whitelisted outputs, size limits) | `.github/scripts/gate_summary.py` | 10 test functions including table breakout, oversized values, and bad report documents | `verified in CI` |
| Composite action interface is as documented and never interpolates inputs into shell | `action.yml` | `test_composite_action_declares_the_documented_interface`; `INJ001` | `verified in CI` |
| Action end to end on a runner (install, assess, comment, artifact, exit code) | `action.yml`, `ci.yml` gate job | `pgctl assess` accepts every flag the action passes (checked locally); full action not run on a runner. The `after` example passes the gate locally (97.9, grade A) | `configured, runs on first push` |
| The published HTML scorecard is built only if the gate passes (`make report` depends on `assess-after`) | `pages.yml`, `Makefile` | none | `configured, runs on first push` |
| OSSF Scorecard | `scorecard.yml` | none | `configured, runs on first push` |
| End-to-end chaos on kind | `e2e-kind.yml` | Header states it is **not executed yet** (`test_e2e_workflow_states_it_has_not_run`) | `configured, runs on first push` |

## 7. AI-assisted workflow (OWASP LLM Top 10; threat model)

| Control | Where | Local evidence | Status |
| ------- | ----- | -------------- | ------ |
| Review workflow is off by default, trust-gated, token-free, narrow tools | `claude-review.yml` | `test_claude_review_is_off_by_default_and_trust_gated` | `verified in CI` for the configuration; the behaviour is `configured, runs on first push` |
| Local agent guardrails (permissions, hooks, sandbox) | `.claude/settings.json`, `.claude/hooks/` | See section 4 | `verified in CI` for the hooks; permission rules are `configured` (enforced by the client, not by this repository) |
| Model narration of a report cannot be proven benign | n/a | n/a | `documented only` (residual risk in [threat-model.md](threat-model.md)) |

## How to keep this honest

- When a workflow first runs, change its row only after reading the run's logs, and link the run.
- When a control is added, add its row in the same pull request; when a test goes away, its row
  drops to `configured` or `documented only`.
- `tests/test_workflows.py` fails if the expected workflows disappear, but **no test checks this
  file**. Review it like code.
