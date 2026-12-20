# Disaster recovery tiering model

A generic, vendor-neutral tier model with a conceptual mapping to Azure primitives. It exists to answer three questions for any service: **how much data can we lose, how long can we be down, and what would we have to show to prove it?**

The targets here are illustrative defaults. A real tier assignment comes from a business impact analysis, not from an engineering preference, and a real organization will tune the numbers. The structure (and the insistence on *evidence*) is the reusable part.

## 1. How this connects to the rest of the repository

- `service.yaml` carries `metadata.tier` (0 for critical through 3 for best effort) and `spec.recovery.{rpoMinutes,rtoMinutes}`. The fictional `shop-api` is **tier 1** with RPO 15 min and RTO 60 min, which matches the tier 1 row below.
- The assessment engine can check that a declared tier and its declared recovery targets are consistent, and can look for redundancy in configuration. It cannot prove that a restore works. That evidence comes from a DR exercise, planned with the [DR test plan](dr-test-plan.md).
- Failure drills at the pod and node level run on the local demo ([architecture, deployment view](../architecture.md#5-deployment-views)); region-level behaviour is covered conceptually here and in the [storage failover runbook](../runbooks/regional-outage-storage-failover.md).

## 2. Definitions

| Term | Meaning |
|---|---|
| **RPO** (recovery point objective) | The maximum tolerable data loss, measured as time. RPO 15 min means the recovered system may be missing up to the last 15 minutes of writes. |
| **RTO** (recovery time objective) | The maximum tolerable time from the start of impact to restored service. Measure it from when users are affected, not from when someone declared an incident. |
| **Tier** | A bundle of RPO, RTO and the design pattern and test cadence that can meet them. |
| **Failure scope** | What failed: a process, a node, an availability zone, a region, a dependency, or the *data itself*. Different scopes need different mechanisms. |

**Replication is not backup.** Replication copies *whatever was written*, including corruption, a bad deployment's malformed data and a malicious or accidental delete, to the second copy within seconds or minutes. Backups, versioning, soft delete and point-in-time restore protect against the data being wrong. Every tier below needs both, in proportion.

| Failure scope | Protected by | Not protected by |
|---|---|---|
| Process or node | Replicas, health checks, scheduler | Single instance |
| Availability zone | Zone-redundant design; spread across zones | Single-zone ("zonal") resources |
| Region | Second region with data replication and a way to route traffic | Zone redundancy alone |
| Logical corruption, deletion, ransomware | Backups with retention, immutability, point-in-time restore, soft delete | Replication, geo-redundancy |
| Bad deployment or configuration | Staged rollouts, fast rollback, feature flags | Anything that deploys to every region at once |
| Dependency or vendor outage | Degradation design, circuit breakers, alternate provider where justified | Treating the dependency as infallible |

## 3. The tiers

| | **Tier 0** | **Tier 1** | **Tier 2** | **Tier 3** |
|---|---|---|---|---|
| Meaning | Mission critical: outage is an immediate, severe business event | Business critical: outage is costly, short tolerance | Business important: tolerated for hours | Best effort: tolerated for days |
| Typical workload | Payments, authentication, core transaction path | Checkout, order management (`shop-api`) | Back-office, reporting, internal tools | Batch, dev and test, archives |
| **RPO target** | near zero (at most 1 min inside a region, at most 5 min across regions) | at most 15 min | at most 4 h | at most 24 h |
| **RTO target** | at most 15 min, automated | at most 1 h | at most 8 h | at most 72 h |
| Zone redundancy | Required | Required | Recommended where low cost | Optional |
| Region strategy | Active-active, or active-passive with automated failover | Warm standby | Pilot light | Backup and restore |
| Failover | Automatic, tested continuously | Semi-automatic: automatic detection, human decision to fail over | Manual, runbook-driven | Rebuild from code and backups |
| Relative cost | highest (roughly 2x or more) | high (about 1.3x to 1.7x) | moderate (about 1.1x to 1.3x) | lowest |

Cost multipliers are rough orders of magnitude for planning conversations, not a quote.

### Constraints that apply to every tier

1. **A service cannot be more resilient than its critical dependencies.** A critical dependency must sit in the same tier as the service that needs it, or a more critical one (tier number equal or lower). Otherwise the service's tier is aspirational. Availability multiplies along a serial hard-dependency chain: a service at 99.95% that needs a dependency at 99.9% has an upper bound of 0.9995 x 0.999 = 99.85%.
2. **RTO is bounded by data volume.** A restore cannot be faster than moving the data. Restoring 5 TB at 200 MB/s takes 5,000,000 MB / 200 MB/s = 25,000 s, which is about 6.9 hours, before any provisioning or validation. At that throughput a tier 1 RTO of 60 minutes with a 5 TB restore is arithmetically impossible (it would need about 1.4 GB/s sustained), so tier 1 data generally needs a live replica, not a restore.
3. **Capacity must exist in the recovery location.** A second region with no quota or reserved capacity is a plan that fails at the moment of use.
4. **Tiers do not inflate for free.** If everything is tier 0, nothing is. Each service's tier needs an owner and a justification, reviewed annually.

## 4. Design patterns by tier

### Tier 0: active-active (multi-region)

Both regions serve live traffic, with data replicated or partitioned so either can serve alone.

- **Strengths:** failover is a traffic shift, not a recovery; RTO approaches zero; the standby path is exercised constantly because it is the live path.
- **What usually goes wrong:** write conflicts and consistency anomalies in the data layer; **capacity**. If each region runs at 60% of its capacity, a regional loss pushes the survivor to 120%. With N equal regions, each must be able to absorb its share of a lost region, so it can run at no more than (N-1)/N of its capacity (50% for two regions, about 67% for three) unless it can scale out quickly; traffic routing that fails over slower than expected; shared global dependencies (identity, DNS, configuration) that are themselves single points.
- **Test:** shift traffic away from one region on purpose, regularly.

### Tier 1: warm standby

A reduced but running copy of the stack in a second region, with data replicated continuously and capacity ready to scale up.

- **Strengths:** RTO in minutes to an hour; the standby is real and testable; cheaper than active-active.
- **What usually goes wrong:** **drift** between primary and standby (configuration, secrets, versions); the standby's scale-up is slower than assumed because of quota or provisioning; replication lag exceeds RPO at the worst time (an outage often *coincides* with a lagging replica); failover is attempted for the first time during an incident.
- **Test:** scheduled failover exercise with measured RTO and data loss.

### Tier 2: pilot light

Data is replicated or restored to a second region, but compute is defined in code and not running, or runs at minimum. On a disaster the stack is built out and traffic is moved.

- **Strengths:** low steady-state cost; forces the infrastructure to be reproducible from code.
- **What usually goes wrong:** the build-out has never been run at full scale; hidden dependencies are discovered during the incident; provisioning order issues; RTO is dominated by provisioning and data restore, not by the failover decision.
- **Test:** rebuild in the second region from code and backups, and time it.

### Tier 3: backup and restore

Backups are stored in a separate failure domain; recovery means rebuilding the environment and restoring data.

- **Strengths:** cheapest; also the control that protects every other tier against corruption and deletion.
- **What usually goes wrong:** **backups that have never been restored**; backups in the same failure domain as the data; retention shorter than the time to notice corruption; restore time that scales with data size (see the arithmetic above).
- **Test:** a real restore into an isolated environment, with integrity checks.

## 5. Mapping to Azure primitives (conceptual)

This is a map, not a design. Names refer to Microsoft's documentation and **must be verified against current documentation**: services, SKUs, regional availability and limits change.

| Concern | Azure primitive (conceptual) | Notes and caveats |
|---|---|---|
| Survive a zone loss | Availability zones; zone-redundant services; node pools spread across zones | "Zone-redundant" (service spreads across zones and manages failover) differs from "zonal" (you choose one zone and build redundancy yourself). Not every region has zones, and not every SKU supports them. See *What Are Azure Availability Zones?* |
| Survive a region loss | A second region; paired regions where they exist | Pairing does not give automatic DR or failover on its own, and many regions are unpaired. You design, deploy and operate the second region. See *Azure Region Pairs and Nonpaired Regions* |
| Data durability and replication (storage) | Storage redundancy: LRS, ZRS, GRS, GZRS, and the read-access variants RA-GRS and RA-GZRS | Geo-replication is **asynchronous**, so RPO is not zero, and an unplanned account failover can lose unreplicated writes. See *Azure Storage redundancy* and the [failover runbook](../runbooks/regional-outage-storage-failover.md) |
| Data replication (databases) | Each managed database's own geo-replication or failover-group capability, or multi-region writes where offered | Capabilities, consistency and failover behaviour are service-specific: read that service's reliability guide |
| Traffic routing between regions | Azure Front Door (global edge routing with health probes) or Azure Traffic Manager (DNS-based routing) | DNS-based routing depends on resolver and client caching, so failover is not instantaneous and TTLs matter. See each service's overview |
| VM and IaaS recovery | Azure Site Recovery (replication and orchestrated failover of VMs) | For lift-and-shift estates. Container and PaaS workloads usually rely on redeploying from code plus replicated data instead |
| Backup, corruption and ransomware | Azure Backup, backup vault redundancy and cross-region restore options, soft delete and immutability where offered | The control for logical corruption. Check vault redundancy, retention and **restore** behaviour |
| Kubernetes | Separate clusters per region, deployed from the same code (infrastructure as code plus GitOps or CI); state held in managed data services | Treat the cluster as replaceable. Do not rely on backing up a cluster as the primary DR plan for stateful data |
| Secrets, registry, identity | Key Vault, container registry geo-replication, directory services | Easy-to-forget single-region dependencies. Verify each one's own replication behaviour |
| Monitoring | Log Analytics and metrics stores | Keep detection and runbooks reachable when the primary region is impaired |
| Testing in a real subscription | Azure Chaos Studio and the planned-failover options of individual services | The kind demo here cannot do this ([ADR-008](../adr/ADR-008-zero-cost-infrastructure.md)) |

Cross-cutting guidance: the Azure Well-Architected Framework reliability pillar article *Architecture strategies for disaster recovery* recommends tiering workloads by business criticality, defining disaster thresholds and communication roles in advance, matching replication to RPO, treating failback as a separate documented process, and testing through tabletop exercises, non-production dry runs and production drills.

## 6. Test cadence per tier

An untested recovery plan is a hypothesis. A DR claim whose last test is older than its cadence is **expired**, and should be treated as unknown (an open question) until it is retested.

| Activity | Tier 0 | Tier 1 | Tier 2 | Tier 3 |
|---|---|---|---|---|
| Automated component and zone-loss experiments (pre-production) | Continuous | Monthly | Quarterly | Optional |
| Backup **restore** test with integrity validation | Monthly, automated | Quarterly | Every 6 months | Annually |
| Regional failover or evacuation exercise | Quarterly, including production traffic shift where safe | Every 6 months | Annually (pilot-light build-out) | Annually, rebuild from backup (sample) |
| Tabletop (decision-making, comms, escalation) | Quarterly | Every 6 months | Annually | Optional |
| Runbook review | Quarterly, and after every incident | Every 6 months | Annually | Annually |
| Tier and dependency review | Annually | Annually | Annually | Annually |

Each exercise follows the [DR test plan](dr-test-plan.md): defined success criteria, measured RTO and RPO, evidence kept, action items tracked to completion.

## 7. Evidence a tier-N service must be able to show

The principle is the same as the rest of the project ([ADR-001](../adr/ADR-001-evidence-first-findings.md)): **a DR claim is only as good as the evidence behind it.** The table lists the evidence by tier, what the assessment engine can see today, and what remains an open question until someone attaches evidence.

Legend: **S** = visible to `pgctl assess` as static evidence (service declaration, Terraform plan, Kubernetes manifests, Prometheus rules, workflows). **A** = an artifact the engine does not parse today; it surfaces as an `open_question` until a loader exists or a reviewer attaches and accepts it.

| # | Evidence | T0 | T1 | T2 | T3 | Seen as |
|---|---|---|---|---|---|---|
| E1 | Tier and recovery targets declared in `service.yaml`, internally consistent with the tier table | Yes | Yes | Yes | Yes | S (`SVC-*`) |
| E2 | Zone redundancy in compute and data: node pools or replicas spread across zones, zone-redundant storage | Yes | Yes | Recommended | Optional | S (`K8S-REL-*`, `TF-REL-*`) |
| E3 | Cross-region data replication in infrastructure code | Yes | Yes | Replicated or backed up | Backup only | S (`TF-REL-*`) |
| E4 | Backups configured with retention, soft delete or immutability, point-in-time restore where supported | Yes | Yes | Yes | Yes | S (`TF-REL-*`) |
| E5 | SLOs defined, with multiwindow burn-rate alerts that link to a runbook | Yes | Yes | Yes | Optional | S (`OBS-*`) |
| E6 | Alert on replication lag or last-sync age | Yes | Yes | Optional | n/a | S where expressible as a rule (`OBS-*`) |
| E7 | Resource requests, limits, probes and disruption budgets on workloads | Yes | Yes | Yes | Recommended | S (`K8S-REL-*`) |
| E8 | Failover and restore runbooks with a review date inside the cadence | Yes | Yes | Yes | Yes | A |
| E9 | Most recent restore test report with measured RTO and RPO inside the cadence | Yes | Yes | Yes | Yes | A |
| E10 | Most recent DR exercise report meeting its success criteria | Yes | Yes | Yes | Sample | A |
| E11 | Quota and capacity confirmed in the recovery region | Yes | Yes | Yes | n/a | A |
| E12 | Critical dependencies in the same or a more critical tier | Yes | Yes | Yes | Yes | A today: the declaration lists dependencies and whether they are critical, but not their tier |

What this means in practice: the engine is designed to flag a tier 1 service for missing zone redundancy or missing burn-rate alerts (see [rules.md](../rules.md) for the rules that exist today). It cannot tell you that a restore works. The fastest way to move that from an open question to a fact is to run the [DR test plan](dr-test-plan.md) and keep the report next to the service.

## 8. Anti-patterns

- **Replication treated as backup.** See section 2.
- **Backups in the same failure domain** as the data they protect, or never restored.
- **Measuring RTO from the declaration of an incident** rather than from the start of user impact.
- **A secondary with no quota.** Discovered during the incident.
- **Configuration drift** between primary and standby, from manual changes in one region.
- **Failover that has only ever been run in a diagram.**
- **Single-region dependencies**: identity, DNS, registry, secrets, monitoring, CI runners.
- **Tier inflation.** Everything tier 0 means resources spread so thin that nothing is.
- **No failback plan.** The WAF guidance treats failback as its own process, and the [storage runbook](../runbooks/regional-outage-storage-failover.md) shows why: after some failovers the original region cannot simply be switched back.

## 9. References

Official documentation (verify current content; names as published on Microsoft Learn):

- *Architecture strategies for disaster recovery*, Microsoft Azure Well-Architected Framework, reliability pillar.
- *What Are Azure Availability Zones?*
- *Azure Region Pairs and Nonpaired Regions*
- *Azure Storage redundancy*
- *Disaster recovery and storage account failover*
- *Azure Front Door Overview*, *Azure Traffic Manager overview*
- *Azure Site Recovery* and *Azure Backup* overviews
- Google SRE Workbook, for SLO-based alerting used in the companion documents.
