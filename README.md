<div align="center">

<img src="docs/assets/banner.svg" alt="Proving Ground: Don't claim resilience. Prove it." width="100%">

[![CI](https://github.com/ajayk-ops/proving-ground/actions/workflows/ci.yml/badge.svg)](https://github.com/ajayk-ops/proving-ground/actions/workflows/ci.yml)
[![Security](https://github.com/ajayk-ops/proving-ground/actions/workflows/security.yml/badge.svg)](https://github.com/ajayk-ops/proving-ground/actions/workflows/security.yml)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/ajayk-ops/proving-ground/badge)](https://securityscorecards.dev/viewer/?uri=github.com/ajayk-ops/proving-ground)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**[Live scorecard](https://ajayk-ops.github.io/proving-ground/)** · **[Architecture](docs/architecture.md)** · **[10 ADRs](docs/adr/README.md)** · **[Threat model](docs/security/threat-model.md)** · **[Agentic workflow](docs/agentic-workflow.md)**

</div>

---

Most "resilient by design" claims are slides. **Proving Ground** makes them executable: it reads the evidence a team already has (Kubernetes manifests, Terraform plans, Prometheus rules, CI workflows, Dockerfiles), scores it against the five Well-Architected pillars, generates the SLO alerting, runs the chaos experiments, writes the blameless postmortem, and **fails the pull request when it drops below your bar** (score, coverage or severity thresholds; `pgctl diff --fail-on-regression` gates on deltas).

Two rules shape everything:

1. **No evidence, no claim.** A finding can be `pass` or `fail` only if it cites a file, a line and a hash. Missing evidence becomes an *open question*, never a silent pass.
2. **Deterministic core, LLM at the edges.** Scoring, rules and SLO math are plain, tested code. Claude agents triage, narrate, propose rules and adversarially verify. They never decide pass or fail, and hooks (not prompts) enforce what they may touch.

## The 60-second demo

```console
$ pip install -e . && make gate-demo
```

`examples/shop-api/before` is a realistically sloppy service. `examples/shop-api/after` is the same service, fixed. The gate blocks the first and passes the second:

```text
before   score 18.3/100  grade F   gate FAILED  (21 high+ findings: root containers, :latest, no probes,
                                               public storage, unpinned CI actions, no SLO alerts ...)
after    score 97.9/100  grade A   gate passed (6 low/medium gaps left, on purpose, see GAPS.md)

pgctl diff   +79.6   reliability +87.7 · security +65.5 · ops +56.6 · performance +100 · cost +100
             54 rules fixed, 0 regressed
```

A scorecard that says 100/100 is lying, so `after` keeps honest gaps (image digest pinning, SBOM, signing) and [explains each one](examples/shop-api/after/GAPS.md).

## The loop

| Step | Command | You get |
|---|---|---|
| **Declare** | `service.yaml` | tier, SLOs, RPO/RTO, dependencies, data class |
| **Assess** | `pgctl assess PATH` | 85 rules, 5 pillars; Evidence Map, Risks & Gaps, Open Questions, SARIF, HTML scorecard |
| **Attack** | `make e2e` | Chaos Mesh game day on a local 3-zone kind cluster, abort conditions built in |
| **Measure** | `pgctl slo gen / simulate / budget` | multiwindow multi-burn-rate Prometheus rules (promtool-checked), error-budget math |
| **Learn** | `pgctl postmortem new / lint` | blameless postmortem from the experiment result, linted for blame language and missing owners |
| **Gate** | `action.yml` | reusable GitHub Action: score, coverage and severity thresholds, step summary, code-scanning upload |

Plus `pgctl redundancy advise`: an Azure Storage redundancy advisor (LRS to RA-GZRS) that refuses to recommend an option that cannot meet the stated failure scenario, and cites the documentation behind every fact.

## What's inside

| Area | What it demonstrates | Start here |
|---|---|---|
| **Assessment engine** | 85 declarative YAML rules plus cross-resource checks; coverage-gated grading (low evidence gives `N/A`, not a flattering number); hardened parsers (size, depth, alias and symlink limits) | [evidence model](docs/evidence-model.md) · [rule catalogue](docs/rules.md) |
| **SRE / SLO** | burn-rate thresholds derived from first principles, alert simulator, generated rules validated with `promtool check` and `promtool test` | [SLO math](docs/slo-math.md) · [SLO spec](docs/slo/shop-api-slo-spec.md) |
| **Chaos & game days** | pod-kill, network, CPU experiments with hypotheses and abort conditions; a runnable stdlib-only sample app with graceful drain and a circuit breaker | [infra/chaos](infra/chaos/README.md) · [apps/shop-api](apps/shop-api/README.md) |
| **Resilience & DR** | tiering model, DR test plan, five runbooks, geo-failover decision runbook | [DR tiering](docs/dr/tiering.md) · [runbooks](docs/runbooks/README.md) |
| **IaC (Azure)** | zone/geo-redundant storage, immutable-vault pattern, tag-based cost allocation, Chaos Studio, all as Terraform | [infra/terraform](infra/terraform/azure-baseline/README.md) |
| **Claude agent layer** | 7 least-privilege subagents (incl. an adversarial *evidence-verifier* and a *red-team*), 7 skills, 5 slash commands, enforced hooks, a Claude Code plugin marketplace, a read-only MCP server | [agentic workflow](docs/agentic-workflow.md) |
| **Agent security** | hooks fail closed; MCP tools are path-confined and read-only; 19 prompt-injection payloads prove the engine never obeys scanned content; mapped to OWASP LLM Top 10 | [threat model](docs/security/threat-model.md) · [evals](evals/README.md) |
| **DevSecOps** | every Action pinned to a commit SHA, least-privilege tokens, CodeQL, gitleaks, Trivy, Checkov, zizmor, SBOM, keyless signing and build provenance, Scorecard | [controls matrix](docs/security/controls-matrix.md) |

## Try the pieces

```bash
pgctl assess examples/shop-api/after --service examples/shop-api/after/service.yaml --out out/ --sarif out/pgctl.sarif
pgctl slo gen examples/shop-api/after/service.yaml          # Prometheus burn-rate rules
pgctl slo nines                                              # what each extra nine really costs
pgctl redundancy advise --survive region --read-secondary --rpo 15 --budget balanced
pgctl postmortem new --from-experiment infra/chaos/results/example-pod-kill.json
pgctl rules explain K8S-REL-001
```

Use it as a PR gate in any repo:

```yaml
- uses: ajayk-ops/proving-ground@v0.1.0   # pin to a SHA in your own workflows
  with: { path: ., fail-under: 70, fail-on: high, min-coverage: 60 }
```

Use the agents in Claude Code: `/plugin marketplace add ajayk-ops/proving-ground`, then install `sre-agent-kit`.

## Honest status

- **Tested here:** 2,000+ automated tests (engine, SLO math, redundancy invariants, hooks, MCP path confinement, injection evals, workflow linter, sample app, scripts). The MCP stdio-protocol tests need the optional `mcp` extra and are skipped in CI for now. Generated alert rules were checked with `promtool` during development, and an independent audit probed the hooks, MCP confinement and parsers with hostile inputs.
- **Written and statically checked, not yet exercised against live systems:** the kind/Helm/Chaos Mesh game day (its scripts are tested against a `kubectl` test double), the Terraform baseline (parsed, not `plan`ned), and the GitHub workflows (linted with actionlint, zizmor and shellcheck; they first run on push).
- **Synthetic data only.** `example-corp` and `shop-api` are fictional. The sample postmortem and its numbers are generated from a synthetic experiment and labelled as such; `make e2e` produces a real one.
- **Hooks are tripwires, not a sandbox.** The docs say what they do and do not stop.

## What this is not

Not a replacement for Trivy, Checkov or Kubescape: they find misconfigurations; this ties findings to evidence, SLOs and experiments, and gates on the delta. Not a CSPM. Not an LLM that "judges" your architecture.

## Repo map

```
src/pgctl/        engine, rules (YAML), scoring, SARIF + HTML reports, SLO, redundancy, postmortem
src/pgctl_mcp/    read-only MCP server (optional extra)
.claude/          agents, skills, commands, hooks, settings      plugins/   packaged copy (drift-tested)
apps/shop-api/    sample service        examples/   before/after delivery configs
infra/            kind, observability, chaos, terraform           scripts/   game-day tooling
evals/            prompt-injection and verifier evals             docs/      architecture, ADRs, runbooks, DR, security
```

## How it was built

Designed and directed by Ajay Kasturi; implemented with a coordinated multi-agent Claude workflow: contract first, disjoint ownership, independent audit. [ADR-010](docs/adr/ADR-010-contract-first-parallel-agent-build.md) describes the process and its failure modes. Every design decision is recorded in an ADR so it can be questioned.

## Contributing & security

See [CONTRIBUTING.md](CONTRIBUTING.md) (adding a rule takes one YAML file and two fixtures) and [SECURITY.md](SECURITY.md). MIT licensed.
