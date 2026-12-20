# Security posture

An honest statement of where this project stands: what is defended, what is not, and what is not yet
known. "As of" date for every statement below: **2026-12-19**. Status labels are defined in
[controls-matrix.md](controls-matrix.md); the design reasoning is in [threat-model.md](threat-model.md),
[supply-chain.md](supply-chain.md) and [ci-hardening.md](ci-hardening.md).

## In one paragraph

Proving Ground is a single-maintainer, pre-1.0 project with synthetic data only and one runtime
dependency. Its CI and release pipeline were written to a strict policy (pinned, least-privilege,
no stored secrets, signed and attested releases) and the policy that can be checked offline is
checked by tests. **None of the GitHub-hosted parts has run.** That is the single most important
fact about this repository's security today, and the first-push checklist below exists to close it.

## What is evidenced today

Run locally on 2026-12-19, with the same commands the workflows use unless stated.

| Check | Result |
| ----- | ------ |
| `tests/test_workflows.py` (policy checker, mutation tests, lock-file and config invariants, gate script) | 57 tests, passing |
| `.github/scripts/check_workflows.py` over all workflows and `action.yml` | 0 violations |
| actionlint 1.7.12 + shellcheck on the workflows | clean (after fixes) |
| zizmor 1.33.1, offline, auditor persona, over `.github/workflows`, `action.yml`, `.github/dependabot.yml` | no findings; 1 reviewed inline ignore and the `self-repository` audit disabled in `.github/zizmor.yml` (see its comment). Online audits ran on GitHub; first push was red until the sample workflows were excluded from the scan |
| gitleaks 8.30.1 over the working tree | 0 findings; allowlist canary behaves as designed |
| Hash-locked installs (`--require-hashes`) for `ci-tools` and `ci-checkov` | succeeded, `pip check` clean, **Python 3.13 only** |
| pip-audit on all four locks | clean on `runtime`, `ci-tools`, `ci-zizmor`; `ci-checkov` carries 7 reviewed exceptions (below) |
| Reproducible build | two builds, identical SHA-256 for wheel and sdist (with a stub README) |
| CycloneDX SBOM | generated and validated against its schema |
| Checkov 3.4.14 with `.github/checkov.yaml` | clean except `CKV2_K8S_6` on `infra/chaos/loadgen-job.yaml`; a NetworkPolicy was added afterwards and Checkov has **not been re-run since**; 9 checks skipped with reasons (below) |
| Trivy 0.70.0 (config, secrets) | infra config clean at HIGH/CRITICAL; `examples/after` has 1 MEDIUM (`KSV-0125`, untrusted registry; that scan is report-only). **Vulnerability scanning was not run** (database host unreachable from the build environment) |
| Prompt-injection corpus, hook and MCP-confinement tests | passing locally |

## Reviewed vulnerability exceptions (re-review by 2027-03-20)

`security.yml` runs pip-audit with `--strict` on every lock file. The first push failed it on
`ci-checkov.txt`. Nothing here is a runtime dependency of `pgctl`; `runtime.txt` is clean.

| Package | Advisories | Why it cannot be fixed by bumping | Exposure |
| ------- | ---------- | --------------------------------- | -------- |
| asteval 1.0.6 | PYSEC-2026-3807, GHSA-9w56-46f6-3qhx (fixed in 1.0.9) | Checkov 3.4.15, the latest release, hard-pins `asteval==1.0.6` | Needs attacker-controlled expressions given to asteval's interpreter. Checkov uses it for its own policy expressions, in an ephemeral CI job with a read-only token |
| orjson 3.13.0 | PYSEC-2026-4403 to 4406 (memory-safety bugs on crafted input) | 3.13.0 is the newest release and no fixed version exists | Checkov parses repository JSON with it. Same isolation as above; a fork PR is the only untrusted input path |
| ecdsa 0.19.2 | PYSEC-2026-1325 (Minerva timing attack; upstream will not fix) | no fix will be released | The attack needs signing operations against a secret key, which this job never performs |

The exceptions are listed by advisory id in the `pip-audit` step of `security.yml`, so any *new*
advisory in `ci-checkov.txt` still fails the job. Drop an exception when Checkov releases a version
that no longer pins the package, or replace Checkov in CI if none appears.

## What is defended

- **Workflow compromise paths**: no `pull_request_target`, no stored secrets, SHA-pinned actions,
  per-job least privilege, no Actions cache, no expression injection into shell. Enforced by a
  policy checker that has mutation tests proving each rule fires.
- **Supply chain**: one runtime dependency; every CI tool hash-locked; binaries checksum-verified;
  7-day adoption delay; signed, attested, SBOM-bearing, reproducible releases (configured).
- **The tool's own inputs**: the engine treats scanned files as data and has a corpus-driven
  regression test for embedded instructions; the Resilience Gate escapes and whitelists whatever
  it echoes into PR comments, summaries and outputs.
- **The agent workflow**: permission allow/deny/ask rules, tripwire hooks, a path guard, a confined
  MCP server, and an AI review workflow that is off by default and has a three-command tool list.

## What is not defended, and why it is acceptable here (or not)

1. **Nothing has run on GitHub.** Unknowns: first-run failures on Python 3.11 and 3.12 (the locks
   were only installed on 3.13), runner image differences, Dependabot behaviour on `uv`-generated
   hash files, CodeQL on a fresh repository, Trivy and Scorecard network behaviour. Expect the first
   push to be red somewhere. *Closes when:* every workflow has a green run and the matrix rows link
   to those runs.
2. **Runner egress is observed, not blocked.** `harden-runner` runs in audit mode. A compromised
   dependency could still reach the network during a job. *Closes when:* an allowed-endpoints list is
   derived from real runs and the mode is switched to `block`.
3. **Settings that live outside the repository are unenforced.** Branch ruleset, required reviews,
   required status checks, fork-PR approval, push protection, private vulnerability reporting,
   environment reviewers, Pages source. Until they are applied, "main is protected" is false and the
   source-integrity half of SLSA is not met. See the checklist in [ci-hardening.md](ci-hardening.md).
4. **No SLSA Build L3.** Build and signing share one workflow file; the build can reach the network;
   build tools come from PyPI without upstream provenance. The defensible statement is "roughly
   Build L2, unproven until the first release".
5. **Pinned actions still fetch mutable content.** `trivy-action` downloads Trivy at a configured
   version; `scorecard-action` runs a container image by tag. SHA-pinning the action does not reach
   those.
6. **The composite action's install is not hash-locked.** For adopters, `pip install` of the action
   directory uses build isolation, so hatchling and PyYAML are fetched from PyPI without hashes.
   This repository's own CI avoids that; the published action does not.
7. **Signed commits are not required.** Without them, authorship of a commit is only as trustworthy
   as the account.
8. **No fuzzing, no DAST, no container image build or scan in CI.** Trivy scans files and
   Dockerfile configuration; no workflow builds the `shop-api` image and scans it, because no
   registry is involved. Shell scripts outside workflows are not shellchecked in CI.
9. **Single maintainer.** A review gate with one person is a process, not a separation of duties.
   CODEOWNERS and "require review" cannot protect against the account owner.
10. **The model's narration is not verified.** Verdicts are deterministic; any prose an LLM writes
    about them is advice. Reports carry their evidence so a reader can check.

## Accepted gaps recorded as scanner exceptions

Listed in `.github/checkov.yaml`, each with its reason. They are **real gaps** in the sample Azure
baseline and the demo manifests, accepted because this is a zero-cost reference module
(ADR-008), not because the scanner is wrong.

| Check(s) | Gap | Why accepted | What closes it |
| -------- | --- | ------------ | -------------- |
| `CKV_AZURE_59`, `CKV_AZURE_189` | Storage account and Key Vault keep public network access enabled | Firewall default is deny; module README states the decision | Private endpoints |
| `CKV2_AZURE_33`, `CKV2_AZURE_32` | No private endpoints | Cost; `examples/shop-api/after/GAPS.md` | Add endpoints and a private DNS zone |
| `CKV2_AZURE_1` | Microsoft-managed keys, not customer-managed | Needs a key, an identity and rotation policy | Key Vault key + storage encryption scope |
| `CKV_AZURE_33`, `CKV2_AZURE_21` | No queue or blob-read diagnostic logging | Needs a Log Analytics workspace | Diagnostic settings |
| `CKV_K8S_43` | Images referenced by tag, not digest | `GAPS.md` #1; no registry in this repository | Build, push and pin by digest |
| `CKV_K8S_15` | `imagePullPolicy` is not `Always` | Images are side-loaded into kind | n/a for local use |

These exceptions are global to the Checkov run. A new Terraform module would inherit the Azure
ones; inline `#checkov:skip` in the `.tf` files is the better long-term form.

## Known issues at the time of writing

Four integration problems found while the pieces were first run together (an engine rule colliding with Kubernetes
`Service` objects, a missing NetworkPolicy on the load-generator namespace, a missing README, and a missing
`.gitignore` entry) were fixed before publication, and an independent audit re-ran the gate, tests and link
check afterwards. What remains open is tracked in the sections above (unrun workflows, unscanned vulnerability
database, Checkov not re-run after the NetworkPolicy fix). Re-run before relying on any status line.

`make assess-before` is **meant** to fail the gate: the Makefile inverts the status so the target
succeeds only when `pgctl` exits 1 and errors on anything else (including a crash, exit 2). A green
`assess-before` therefore means "the gate correctly rejected the insecure example".

## First-push checklist

Do these in order; update [controls-matrix.md](controls-matrix.md) from each run's logs.

1. Create the repository, apply the settings in [ci-hardening.md](ci-hardening.md), enable private
   vulnerability reporting, then push. Replace `ajayk-ops` and `Ajay Kasturi` placeholders first.
2. Read the first run of `ci.yml` and `security.yml`. Expect fixes; do not suppress findings to get
   green. Record the run URLs.
3. Look at the `harden-runner` insights for each job and build the allowed-endpoints list; switch to
   `block` for the release workflow first.
4. Run `e2e-kind.yml` manually. Only after a green run, remove "NOT EXECUTED YET" from its header
   (`test_e2e_workflow_states_it_has_not_run` will need updating).
5. Enable Pages, then check the published scorecard.
6. Cut `v0.1.0` from `main`; verify the signature and attestation with the commands in
   [supply-chain.md](supply-chain.md) before announcing anything about provenance.
7. Optional: set `CLAUDE_REVIEW_ENABLED` and the federation variables; try it on a same-repository
   PR before trusting it.

## Claims this repository can and cannot support

Can support today (with the evidence above): pinned and least-privilege workflow policy with
automated regression tests; hash-locked tooling; a single runtime dependency; a documented threat
model across CI, supply chain and agentic use; deterministic gate logic that resists input-borne
manipulation.

Cannot support until the checklist is done: "the pipeline is green", "releases are signed",
"provenance is verifiable", "the main branch is protected", "runner egress is controlled", "SLSA 3",
"production-ready".

## Reporting

See [SECURITY.md](../../SECURITY.md).
