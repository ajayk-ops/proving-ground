# CI hardening

How the workflows in `.github/workflows/` are written so that a pull request, a dependency, or an
LLM-assisted step cannot turn the build system into the attacker's tool. Status labels
(`verified in CI`, `configured, runs on first push`, `documented only`) are defined in
[controls-matrix.md](controls-matrix.md). **No workflow has run on GitHub yet.** What has been run is
the offline tooling listed under "How this is checked" below.

Reference threat catalogue: the OWASP CI/CD Top 10 and GitHub's "Security hardening for GitHub
Actions" guide. Each section below states the attack, the control here, and where it is enforced.

## Workflow map

| Workflow | Trigger | Job permissions beyond `contents: read` | Purpose |
| -------- | ------- | ---------------------------------------- | ------- |
| `ci.yml` | push, pull_request, dispatch | `security-events: write` (gate job only, SARIF upload) | lint, test matrix (3.11-3.13), reproducible build, resilience gate |
| `security.yml` | push, pull_request, weekly schedule, dispatch | `security-events: write` (codeql, trivy, checkov, zizmor) | CodeQL, gitleaks, Trivy, Checkov, zizmor, dependency review, pip-audit |
| `release.yml` | push of a `v*` tag | `id-token`, `attestations` (signing job); `contents: write` (release job only); `id-token` (pypi job only) | build, SBOM, sign, attest, release, optional PyPI |
| `pages.yml` | push to `main`, dispatch | `pages: write`, `id-token: write` (deploy job only) | publish the HTML scorecard |
| `scorecard.yml` | branch-protection event, weekly schedule, push to `main` | `security-events`, `id-token` | OSSF Scorecard (own file because Scorecard restricts workflow shape) |
| `e2e-kind.yml` | manual and weekly schedule | none | kind cluster + chaos game day. **Not executed yet** (header says so) |
| `claude-review.yml` | `@claude` comment, or `claude-review` label on a same-repo PR | `pull-requests: write`, `id-token: write` | optional AI review. **Disabled** until `vars.CLAUDE_REVIEW_ENABLED` is `true` |

Every workflow sets top-level `permissions: {}` (nothing granted), and each job re-declares exactly
what it needs.

## Attack classes and controls

### 1. "Pwn request": privileged workflow runs attacker code

*Attack.* A `pull_request_target` or `workflow_run` workflow runs with a write token and secrets
but checks out the PR head, so a fork's code executes with those privileges.

*Controls.*
- No workflow uses `pull_request_target` or `workflow_run`. `check_workflows.py` rule `TRIG001`
  fails if one appears together with a checkout of PR-controlled refs, and the policy test covers it.
- Fork PRs get a read-only token and no secrets by GitHub's default. The SARIF upload steps are
  guarded (`not fork`, not Dependabot, file exists) rather than failing noisily.
- `claude-review.yml` uses `issue_comment` (which runs from the default branch), gates on
  `author_association` OWNER/MEMBER/COLLABORATOR, and never checks out PR code; see section 8.

### 2. Over-privileged `GITHUB_TOKEN`

*Controls.* `PERM001` (no top-level `permissions`) and `PERM002` (write at top level) fail the
build. Write scopes are attached to the single job that needs them; the table above lists them all.
`contents: write` exists only in the `github-release` job, which has no checkout and runs no
repository code. `id-token: write` exists only in jobs that mint a signing or deploy identity.

### 3. Expression injection

*Attack.* `run: echo "${{ github.event.pull_request.title }}"` lets a PR title become shell.

*Controls.* `INJ001` flags attacker-influenced contexts (anything under `github.event.`, `github.head_ref`,
`github.base_ref`, `github.ref`, `github.ref_name`, and `inputs.*`) when interpolated into `run:`
or `script:`. Values are passed through `env:` and quoted. The composite `action.yml` follows
the same rule and wraps pgctl's console output in `::stop-commands::` so text from the *scanned*
repository cannot issue workflow commands. The summary and outputs are produced by
`.github/scripts/gate_summary.py`, which escapes Markdown, caps lengths, and whitelists output
values to `[0-9A-Za-z./%-]` (tested, including table-breakout and oversized-value cases).

### 4. Cache poisoning

*Attack.* A low-trust job writes a poisoned cache entry that a privileged job (release) later
restores.

*Controls.* No `actions/cache` and no `cache:` input on any `setup-*` action (`CACHE002`). Python
tooling is installed from hash-locked files instead. Each workflow also sets the top-level
`cache-mode: none` (`CACHE001`), GitHub's switch that disables the runtime cache service for the
whole workflow. Cost: slower runs. That is a deliberate trade, and the release job is the
reason. (`cache-mode` is newer than actionlint 1.7.12, so the lint step ignores that single
"unexpected key" message; the ignore is narrow and visible in `ci.yml`.)

### 5. Third-party action and tool compromise

*Attack.* An action's tag is moved to malicious code (a mutable reference), or a legitimate
maintainer account is compromised.

*Real example.* In March 2026 the `aquasecurity/trivy-action` tags were force-pushed (advisory
GHSA-69fq-xp46-6x23; most tags were affected, `0.35.0` was among the safe ones). A SHA pin is the control the
advisory recommends: a mutable tag silently changes what runs, a commit SHA does not. This
repository pins by SHA and waits 7 days before adopting a release.

*Controls.*
- `PIN001`/`PIN002`: every `uses:` is `@<40-hex> # vX.Y.Z`. zizmor's `unpinned-uses` audit with a
  `hash-pin` policy (`.github/zizmor.yml`) is a second, independent check.
- Dependabot, grouped weekly with a 7-day cooldown, proposes bumps as reviewable diffs.
- Prefer binaries with a committed SHA-256 (gitleaks, actionlint) and hash-locked PyPI installs
  (Checkov, zizmor) over wrapper actions. The full tag-to-SHA table is in
  [supply-chain.md](supply-chain.md).
- Limits: a pinned action can still fetch a mutable thing (`trivy-action` downloads Trivy at a
  version this repo sets; `scorecard-action` pulls a container image by tag). Those are upstream
  choices that SHA-pinning the action does not reach.

### 6. Secrets

*Policy.* There are **no stored secrets**. Authentication is `GITHUB_TOKEN` plus OIDC (cosign
keyless, build-provenance attestation, Pages deploy, PyPI trusted publishing, and the Claude review
via workload-identity federation variables). `SEC001` rejects any `secrets.X` other than
`GITHUB_TOKEN` inside an expression. Gitleaks runs in pre-commit and in CI, with a canary script
(`.github/scripts/gitleaks_canary.sh`) that proves the allowlist still allows *marked* fixtures and
still detects an unmarked secret next to them, so a future edit to `.gitleaks.toml` cannot silently
turn the scanner off. `actions/checkout` runs with `persist-credentials: false` (`CHK001`), so the
token is not left in `.git/config` for later steps.

### 7. Runner hardening and job hygiene

- Pinned runner image `ubuntu-24.04` (`RUN001` rejects `*-latest`).
- `step-security/harden-runner` is the first step of every job (`HRD001`) with
  `egress-policy: audit`: it records outbound connections but does **not block** them. Moving to
  `block` needs an allowed-endpoints list built from a few real runs; that list does not exist yet
  because nothing has run. Audit-only is therefore a known weakness, not a finished control.
  (The harden-runner agent also reports telemetry to a third-party service in audit mode; that is a
  trade-off the maintainer accepts or removes by deleting the step, at the cost of `HRD001`.)
- `timeout-minutes` on every job (`TMO001`) and `concurrency` on every workflow (`CON001`).
- No `curl | sh` (`NET001`); no deprecated workflow commands (`CMD001`).
- Third-party binaries are downloaded to `$RUNNER_TEMP` and verified against a committed digest
  before execution.

### 8. The AI-assisted workflow (`claude-review.yml`)

An LLM that reads untrusted text and holds a token is a confused-deputy risk (prompt injection).
The design assumes the model *can* be manipulated and limits what that buys an attacker:

- **Off by default.** The job's `if:` requires `vars.CLAUDE_REVIEW_ENABLED == 'true'` and a human
  sender; a fresh fork or clone runs nothing.
- **Who can trigger it.** `@claude` comments only from OWNER, MEMBER or COLLABORATOR; or a
  maintainer-applied `claude-review` label on a same-repository PR. Fork PRs cannot trigger it.
- **No secrets.** Authentication is federation (OIDC), not an API key in repository secrets.
- **Narrow tools.** `--permission-mode default` with an allow-list: Read, Grep, Glob and three
  read-only `gh pr` commands. No general Bash, no Write, no web tool. `--max-turns 8`.
- **Narrow token.** `contents: read`, `pull-requests: write` (to post one review). It checks out the
  default branch, not the PR head.
- **Reviewed suppression.** zizmor flags `issue_comment` as a dangerous trigger; the single inline
  `zizmor: ignore[dangerous-triggers]` carries the justification above and is the only ignore in
  the tree.

What this does not defend against: a maintainer who deliberately asks the model to review a
hostile PR and then acts on bad advice. The model's output is advice, not authority; merging stays
a human decision. The repository's own `.claude/` hooks guard the *local* agent workflow and are
described in [threat-model.md](threat-model.md); they do not apply to this Actions job.

## How this is checked

| Layer | What | Where |
| ----- | ---- | ----- |
| Repo-specific policy | `check_workflows.py`: 16 rule codes (list below) over every workflow and `action.yml` | `ci.yml` lint job, pre-commit hook `workflow-policy`, `tests/test_workflows.py` |
| Rule self-tests | 21 mutation tests: each rule is shown to fire on a deliberately bad workflow | `tests/test_workflows.py` |
| General workflow linting | actionlint 1.7.12 (+ shellcheck) | `ci.yml` lint job |
| Workflow security audit | zizmor, auditor persona, fails on any finding | `security.yml` zizmor job |
| Code scanning | CodeQL `python` and `actions` languages, `security-extended` | `security.yml` |
| Secrets | gitleaks (pre-commit and CI) + allowlist canary | `.pre-commit-config.yaml`, `security.yml` |
| IaC and image config | Trivy config, Checkov | `security.yml` |
| Dependencies | pip-audit on every lock file, dependency-review on PRs | `security.yml` |

`check_workflows.py` rule codes: `PIN001`, `PIN002`, `PERM001`, `PERM002`, `TRIG001`, `INJ001`,
`SEC001`, `CHK001`, `HRD001`, `TMO001`, `CON001`, `CACHE001`, `CACHE002`, `RUN001`, `NET001`,
`CMD001` (plus `PARSE` for unreadable YAML). Run it locally with
`python .github/scripts/check_workflows.py`; exit status 0 is clean, 1 violations, 2 usage error.

## Repository settings checklist (documented only)

These are GitHub settings. They cannot be enforced from files in the repository, so nothing here is
verified by CI. Apply them on day one:

1. Settings > Actions > General: default workflow permissions **Read repository contents**; do not
   allow Actions to create or approve pull requests.
2. Same page: "Require approval for all external contributors" for fork pull request workflows.
3. Same page: allow only actions that are SHA-pinned ("Require actions to be pinned to a full-length
   commit SHA"), where the plan offers it.
4. Ruleset on the default branch: require pull request, one approving review including code owners
   (`.github/CODEOWNERS`), required status checks (`lint`, `test`, `build`, `resilience-gate`,
   CodeQL, `dependency-review`), linear history, block force pushes and deletions.
5. Settings > Code security: enable private vulnerability reporting (referenced by
   [SECURITY.md](../../SECURITY.md)), secret scanning with push protection, Dependabot alerts.
6. Settings > Pages > Source: **GitHub Actions**. Settings > Environments: create `pypi` and
   `github-pages`; require a reviewer on `pypi`; restrict deployment to the default branch and `v*`
   tags.
7. Tag ruleset for `v*`: restrict creation to maintainers; enable immutable releases if offered.
8. To enable the AI review: set `CLAUDE_REVIEW_ENABLED=true` and the three federation variables read
   in `claude-review.yml`. To enable PyPI: register the trusted publisher, then set `PYPI_PUBLISH=true`.

## Using the Resilience Gate in another repository

The composite action at the repository root (`action.yml`) runs `pgctl assess` against a directory,
writes a score table to the job summary, uploads the report and SARIF, optionally comments on the
pull request, and fails the job when a threshold is missed. Pin it by full SHA like any third-party
action; replace the placeholder with the commit you reviewed.

```yaml
name: resilience
on:
  pull_request:

permissions: {}

concurrency:
  group: resilience-${{ github.ref }}
  cancel-in-progress: true

jobs:
  gate:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    permissions:
      contents: read
      pull-requests: write      # only if comment: "true"
      security-events: write    # only if you upload the SARIF below
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - id: gate
        uses: ajayk-ops/proving-ground@<full-40-hex-commit-sha> # vX.Y.Z
        with:
          path: infra
          service-file: service.yaml
          fail-under: "70"
          fail-on: high
          min-coverage: "60"
          sarif-output: pgctl.sarif
          comment: "true"
      - if: ${{ !cancelled() && hashFiles('pgctl.sarif') != '' }}
        uses: github/codeql-action/upload-sarif@819595899d1cfe1cc8699600736abce75d59edb3 # v4.39.6
        with:
          sarif_file: pgctl.sarif
          category: pgctl-resilience-gate
      - if: ${{ !cancelled() }}
        run: echo "score=${SCORE} grade=${GRADE} coverage=${COVERAGE}"
        env:
          SCORE: ${{ steps.gate.outputs.score }}
          GRADE: ${{ steps.gate.outputs.grade }}
          COVERAGE: ${{ steps.gate.outputs.coverage }}
```

Inputs: `path`, `service-file`, `fail-under`, `fail-on`, `min-coverage`, `sarif-output`, `comment`,
`github-token`, `artifact-name`. Outputs: `score`, `grade`, `coverage`, `exit-code`, `report-path`,
`sarif-path`. The action exits non-zero when the gate fails, after the summary, comment and
artifacts are written, so a red build still carries the evidence.

Two honest caveats for adopters. The action installs pgctl from its own checkout with
`pip install` using build isolation, so the build backend (hatchling) is fetched from PyPI
**without hash checking**; this repository's own CI avoids that with a hash-locked install. And
`ajayk-ops` above is a placeholder until the repository is published.

## Known limits

- Nothing here has executed on GitHub's infrastructure. See [security-posture.md](security-posture.md).
- `egress-policy: audit` observes but does not block.
- Pinned actions can still pull mutable content internally (section 5).
- Settings in the checklist are only as good as the person who applies them.
