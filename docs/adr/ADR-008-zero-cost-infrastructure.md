# ADR-008: Zero-cost infrastructure (kind, plan-only Terraform, free CI, static reports)

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [architecture.md](../architecture.md#5-deployment-views), [ADR-005](ADR-005-minimal-dependencies.md), [ADR-007](ADR-007-synthetic-data-clean-room.md)

## Context and problem statement

Resilience engineering wants real infrastructure: zones, regions, managed services, failures. Real infrastructure costs money, needs credentials, drifts, and has to be torn down. For an open-source project whose claims anyone should be able to reproduce, those are not small costs.

**How much of the real thing do we need to make the claims credible, and what is the cheapest honest way to get it?**

## Decision drivers

- A stranger can reproduce the demo in minutes, with no account and no bill.
- No cloud credentials in the repository, in CI, or on the maintainer's laptop for the sake of the demo.
- No standing infrastructure that can be left running, compromised or forgotten.
- Honest about what the cheap substitute cannot prove.

## Considered options

### Option 1: A live Azure subscription for demos

AKS across real zones, real storage replication, a real second region.

- Good: real zone and region behaviour; real cloud control-plane quirks; impressive screenshots.
- Bad: recurring cost; credentials (even with workload identity federation, a public repository that can assume a cloud role is a standing target); teardown risk and surprise bills; nobody else can reproduce it; results depend on a moving cloud.

### Option 2: Free-tier or credit-funded cloud

- Good: real environment at little cost.
- Bad: credits expire and free tiers have limits that conflict with multi-zone and multi-region demos; the repository's value would silently lapse when the credits did; still needs credentials.

### Option 3: kind, plan-only Terraform, free CI and a static report (chosen)

- **Runtime behaviour:** a local `kind` cluster in Docker. Three worker nodes carry `topology.kubernetes.io/zone` labels to *simulate* zones for scheduling purposes.
- **Cloud configuration:** Terraform is assessed as **plan JSON** (`terraform show -json`). It is never applied by CI, so no provider credentials are needed. The plan files in the examples are checked-in synthetic data.
- **CI:** GitHub Actions. At the time of writing, standard GitHub-hosted runners are free for public repositories; confirm the current terms before relying on this.
- **Publishing:** the scorecard is a single self-contained HTML file with no external assets, so it can be published as a static page (for example on GitHub Pages) at no cost.

- Good: anyone can reproduce the demo; no secrets to leak; no bill; deterministic enough for CI.
- Bad: **it cannot prove regional or real-zone behaviour.** Simulated zones are labels on nodes that share one host and one Docker network. They exercise the scheduler and pod-level failure, not correlated infrastructure failure, network partitions or cloud-provider faults. `make e2e` needs Docker, kind and kubectl, which is heavier than a unit test.

## Decision outcome

Chosen: **Option 3.** The boundary is explicit in the documentation: what the kind demo demonstrates (pod and node failure, rollout behaviour, SLI response, topology spread), and what it does not (anything that depends on a real cloud). Cloud-specific guidance, such as the [storage failover runbook](../runbooks/regional-outage-storage-failover.md) and the [DR tiering model](../dr/tiering.md), is written as conceptual guidance backed by official documentation and hedged where product behaviour matters.

### Consequences

- **Good:** Contributors never need a cloud account. Pull requests from forks run safely because there is nothing to steal.
- **Good:** The honesty of the demo is a feature: each doc says what it cannot show.
- **Bad:** A reader who wants evidence of a real regional failover will not find it here. That evidence belongs in a real environment's DR exercise, using the [DR test plan](../dr/dr-test-plan.md) as a template.
- **Bad:** Plan JSON does not capture everything. Values unknown until apply are absent from a plan, and the engine reports what it can see. Missing data becomes `open_question` ([ADR-001](ADR-001-evidence-first-findings.md)).
- **Neutral:** Pointing the same experiments at a real pre-production cluster is possible in principle and is the intended next step for anyone adopting the approach, but it is not a supported or tested path here and is out of scope for CI.

## Validation

- `make setup` needs network access to install packages; `make test`, `make gate-demo` and `make report` should then run offline, because the core makes no network calls.
- `make e2e` requires Docker, kind and kubectl on the local machine, plus network access to pull container images. No cloud credential is involved.
- A grep of the workflows for cloud login steps or secrets references should find none that the demo depends on.
