# Intentional gaps in `after`

`after` fixes nearly everything `before` gets wrong, and it is **not** a perfect score on purpose. A scorecard
that cannot find a flaw in the "good" example would prove nothing. These four gaps are real, known and
explained (six findings remain in total: gaps 1 and 2 account for CI-004, CI-005, IMG-003 and K8S-SEC-011, and
the last two, K8S-REL-010 and K8S-REL-011, are the low-severity items under "Smaller honesty notes"). Gaps 1 and 2 are things the rule pack can see and flags; gaps 3 and 4 are judgement calls no rule
currently scores, so they are documented here rather than hidden. Run `make assess-after` and read
`out/after/risks-and-gaps.md` for exactly what is flagged today.

| # | Gap | Where | Why it matters | Next step |
|---|-----|-------|----------------|-----------|
| 1 | Image pinned by **tag**, not digest | `k8s/deployment.yaml`, `Dockerfile` (`FROM`) | Tags are mutable. The same `1.4.2` can point at different bytes tomorrow, and a registry compromise is invisible to the cluster. | Resolve digests in CI, commit `image: ...@sha256:...`, let Renovate/Dependabot bump them, enforce with an admission policy. |
| 2 | No **SBOM** and no image **signing/provenance** | `.github/workflows/ci.yml` (test + vulnerability scan only) | Without them you cannot answer "are we affected?" for a new CVE, or prove the running image came from this pipeline. | SBOM step (e.g. syft), keyless signing and attestation (cosign), verify at admission. |
| 3 | **Unscored claim:** no restore-test evidence for `orders-db` | `service.yaml` declares RPO 15 min / RTO 60 min | A declared objective with no drill behind it is a claim, not evidence. No file here proves a restore ever met 15/60. The current rule pack has no rule that asks for that evidence, so nothing scores it; if one is added it must report `open_question`, never `pass`. | Run a restore drill, record timings under `docs/dr/`, and point the rule at that evidence. |
| 4 | **Single-region compute** | `k8s/`, `terraform/plan.json` | GZRS protects the storage data across zones and a paired region, but `shop-api` itself runs in one cluster. A regional outage is a rebuild, and the 60-minute RTO has not been timed. | Warm standby in the paired region, or a timed rebuild-from-IaC runbook, then re-evaluate the tier. |

## Smaller honesty notes

- The container immutability policy in `terraform/plan.json` is **unlocked** (`locked = false`). Locking is
  irreversible and also blocks deleting the container and its storage account, so it should be a deliberate
  production decision, not a default.
- Key Vault and the storage account use a deny-by-default firewall, but no private endpoints are modelled.
- `terraform/plan.json` is hand-authored to the shape of `terraform show -json`; it was not produced by Terraform.
- `prometheus/rules.yaml` is the output of `pgctl slo gen` (`make slo-gen` regenerates and diffs it).
- There is no `preStop` hook or `priorityClassName`: the app drains in-process on SIGTERM (readiness flips, in-flight requests finish), and a priority class is a cluster-level decision. Both are low-severity findings, accepted rather than hidden.
