# Evidence kinds `pgctl assess` understands

| Kind | Looks for | Typical rule families |
|---|---|---|
| kubernetes | multi-document YAML with `kind:` | `K8S-SEC/REL/OPS/PRF/CST-*` |
| terraform | `terraform show -json` plan (`resource_changes[]`, `planned_values`) | `TF-SEC/REL/CST/OPS-*` |
| prometheus | rule files with `groups:` | `OBS-*` (burn-rate alerts, runbook links) |
| github-workflow | `.github/workflows/*.yml` | `CI-*` (permissions, pinned actions) |
| dockerfile | `Dockerfile` | `IMG-*` (root user, pinned base, healthcheck) |
| service | `service.yaml` (`provingground.dev/v1`) | `SVC-*` (owner, tier, RPO/RTO, SLOs) |

Absent kinds turn into `open_question` findings with a concrete question, which lowers **coverage**, not the score.
Not covered at all (say so in reports): runtime behaviour, load, cloud control-plane state, secrets
management beyond what manifests show, human processes. Those need experiments or interviews.
