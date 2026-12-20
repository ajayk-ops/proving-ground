# Runbook: regional outage and Azure Storage account failover (decision runbook)

| Field | Value |
|---|---|
| Scope | A generic decision procedure for an Azure Storage account with geo-redundancy (GRS, GZRS, RA-GRS, RA-GZRS) when the primary region is impaired |
| Service | `shop-api` (fictional) is the running example; nothing here is specific to it |
| Owner | `platform-team` with the data owner role of the affected service |
| Related | [DR tiering](../dr/tiering.md), [DR test plan](../dr/dr-test-plan.md), [SLO burn](slo-burn.md), [redundancy advisor](../redundancy-advisor.md) |
| Last reviewed | 2026-12-19 |

## 0. Read this first

**A storage account failover is a decision with data-loss consequences, not a procedure to run on reflex.** Geo-replication is asynchronous. An unplanned failover promotes a secondary that may be behind the primary, and anything written to the primary but not yet replicated is lost permanently according to the vendor documentation.

**How to read this document.** Vendor behaviour in this runbook is taken from Microsoft's own documentation (listed in [section 11](#11-references)) and kept deliberately conservative. Where behaviour is version-, region-, SKU- or feature-dependent, or where this document could not tie a statement to the documentation, the text is tagged **[verify]**. Product behaviour changes: re-read the linked pages at incident time and again every time this runbook is reviewed. Nothing here has been exercised against a live Azure subscription; the demo in this repository is local ([ADR-008](../adr/ADR-008-zero-cost-infrastructure.md)).

## 1. Trigger

Consider this runbook when **all** are true:

- Reads or writes to the storage account's endpoints are failing or severely degraded for a sustained period, not a blip.
- The failure correlates with a region-level or storage-service incident, confirmed in **Azure Service Health** (and not explained by something local: network rules, private endpoints, firewall, credentials, throttling, DNS, an expired secret).
- Business impact is large enough that waiting is more expensive than the cost of failover.

It is *not* triggered by a single failed request, a latency blip, or an error caused by our own configuration. Failover cannot fix those.

Microsoft may also initiate a failover itself for a region-wide disaster, but the documentation describes this as a rare, catastrophic-case action that is not under customer control. It is not a plan.

## 2. Impact assessment (do this in parallel with section 3)

1. **What depends on this account?** List services, jobs and pipelines. Which are tier 0 or tier 1 ([DR tiering](../dr/tiering.md))?
2. **What can degrade safely?** If the account is RA-GRS or RA-GZRS, **reads can be served from the secondary endpoint** without failing over. For many workloads, "read-only for a while" is far cheaper than a failover. Writes are unavailable until failover completes or the primary recovers.
3. **What is the data-loss tolerance?** The service's declared RPO (for `shop-api`, 15 minutes in `service.yaml`) is the starting point, not a substitute for asking the data owner what a lost write means: a lost log line and a lost payment record are different decisions.
4. **What is the failover time budget?** The service's RTO (60 minutes for `shop-api`). The documentation says customer-managed failover typically completes in under an hour, which is a description, not a guarantee: [verify] and do not plan an RTO on the typical case.

## 3. Facts to hold in your head

Each row is a paraphrase of the vendor documentation. Re-verify.

| Topic | What the documentation says | Consequence for the decision |
|---|---|---|
| Replication to the secondary | Asynchronous. The recovery point is the gap between the latest primary write and the last write that reached the secondary. | RPO is not zero. It is measurable (see Last Sync Time) but not guaranteed. |
| Replication lag guarantee | No numeric SLA for how long replication takes in the general case. A "geo priority replication" option is documented for block blobs with a 15-minute-or-less target; it is a separate capability with its own constraints. | Do not assume 15 minutes. Check whether the option is enabled for this account. [verify] |
| Last Sync Time | The point before which writes are guaranteed on the secondary. Writes after it may be lost. | The core input to the decision. The documentation does not say whether it can be read during an outage. Capture it as early as possible. [verify] |
| Unplanned (customer-managed) failover | For when the primary is unavailable. Endpoints' DNS entries are updated automatically so the secondary becomes the primary. Unreplicated data is lost permanently. The account becomes **LRS in the new primary region**: geo-redundancy is gone until it is rebuilt. | A one-way door for the lost writes, and a period of reduced redundancy afterwards. |
| Planned (customer-managed) failover | For testing or proactive moves while both regions are healthy. Primary and secondary swap, and data loss is not expected. Geo-redundancy is retained. | The safe way to rehearse and the way back (failback). Not available in a true outage. |
| Duration | Typically under an hour. | Plan for longer. [verify] |
| Control plane | The documentation says the storage resource provider does not fail over: management operations stay associated with the original primary region and may be unavailable while it is down. | Expect data-plane operation to work while some management operations do not. |
| Unsupported features | A list exists. Examples include premium block blob accounts, accounts using object replication, NFSv3, and Azure File Sync cloud endpoints. Planned failover is documented as not supporting change feed or point-in-time restore, while unplanned failover does. | Check the account against the current list before the incident, not during it. [verify] |
| After failover | Point-in-time restore points reset to the failover completion time; re-enabling geo-redundancy re-replicates the whole account, with time and cost; archived blobs must be rehydrated first. | Budget for the rebuild. |
| Pairing | Not every Azure region is paired, and pairing by itself provides no automatic DR or failover. | Do not assume the failover target from region names alone; read the secondary location from the account properties. |

## 4. Decision tree

```mermaid
flowchart TD
    S["Primary region impaired"] --> H{"Confirmed in Azure Service Health<br/>as a region or storage incident?"}
    H -->|"No"| L["Debug locally: firewall, private endpoint,<br/>credentials, throttling, DNS.<br/>Failover will not help"]
    H -->|"Yes"| G{"Account geo-redundant?<br/>GRS, GZRS, RA-GRS, RA-GZRS"}
    G -->|"No (LRS or ZRS)"| NG["No account failover is possible.<br/>Options: wait, or restore from backup<br/>to another region per the DR tier"]
    G -->|"Yes"| R{"Read-only acceptable<br/>and account is RA-?"}
    R -->|"Yes"| RO["Serve reads from the secondary endpoint.<br/>Reassess at each update"]
    R -->|"No"| U{"Can the service wait for recovery<br/>within its RTO?<br/>(Vendor ETA, if any)"}
    U -->|"Yes"| WAIT["Wait. Prepare failover in parallel.<br/>Set a hard deadline to decide"]
    U -->|"No or unknown"| LS{"Estimated data loss<br/>(now - Last Sync Time)<br/>within data owner tolerance?"}
    LS -->|"Yes"| AUTH{"Written approval:<br/>service owner, data owner,<br/>incident commander"}
    LS -->|"No"| DO["Data owner decides:<br/>accept loss, or keep waiting.<br/>Record the decision"]
    DO --> AUTH
    AUTH -->|"Approved"| X["Execute unplanned failover,<br/>section 6"]
    AUTH -->|"Not approved"| WAIT
```

**Cases where failover is the wrong tool**

- **Corruption or deletion.** Geo-replication copies bad writes and deletes to the secondary. If the problem is "someone or something wrote the wrong data", failing over moves the problem. Use soft delete, versioning, point-in-time restore or backups instead.
- **A short outage.** If the vendor's recovery ETA is well inside your RTO and data loss is unacceptable, waiting preserves the writes that failover would discard.
- **Application-tier outage.** If only compute is affected, redeploying compute (see [DR tiering](../dr/tiering.md)) is cheaper than failing over data.

## 5. Before failing over

1. **Declare an incident** and assign an incident commander, a scribe and a data owner. Start a timeline in UTC.
2. **Capture Last Sync Time now**, and record the clock time you read it. Then keep recording.

   ```powershell
   # Documented method (Az.Storage 1.11.0 or later):
   (Get-AzStorageAccount -ResourceGroupName <resource-group> -Name <storage-account> `
     -IncludeGeoReplicationStats).GeoReplicationStats.LastSyncTime
   ```

   ```bash
   # Azure CLI equivalent [verify the flag against: az storage account show --help]
   az storage account show --name <storage-account> --resource-group <resource-group> \
     --expand geoReplicationStats --query geoReplicationStats
   ```

   If the value cannot be read, say so in the incident record and make the decision on the worst case that the data owner will accept.
3. **Quantify the exposure.** Loss window = (time of impairment) minus (Last Sync Time), at minimum. Compare it against an *application-level write log* (a table of recent write times or object names that the application keeps independently of the account). The documentation recommends logging writes for exactly this reconciliation.
4. **Check the account against the unsupported-features list** (object replication, NFSv3, premium block blob, File Sync cloud endpoints, unmanaged-disk leases, and others in the current documentation). [verify]
5. **Stop writers** that you control and, where relevant, stop client activity against file shares, so that no new data is written to a primary you are about to abandon, and nothing diverges.
6. **Notify stakeholders** of the expected data-loss window *before* executing. The decision is theirs as much as ours.
7. **Obtain the approval** shown in the decision tree, in the incident record.

## 6. Execute

Use the vendor's documented path. The portal flow (Redundancy page, prepare for customer-managed failover, choose the failover type, confirm) is described in "Initiate a storage account failover". For automation:

```bash
# Options differ by Azure CLI version, in particular how planned vs unplanned is selected.
# Read the current help first. [verify]
az storage account failover --help

# Unplanned failover of one account (illustrative; confirm flags first):
az storage account failover --name <storage-account> --resource-group <resource-group> --no-wait
```

Monitor progress and outcome:

```bash
az storage account show --name <storage-account> --resource-group <resource-group> \
  --query "{primary:primaryLocation, statusOfPrimary:statusOfPrimary, secondary:secondaryLocation, sku:sku.name}"
```

Do not start a second failover while one is in progress. Do not retry in a loop.

## 7. After failing over: verification

- [ ] The account's primary location now equals the former secondary region.
- [ ] The redundancy shown for the account matches what the documentation says to expect after an unplanned failover (LRS in the new primary). Record it. **The service is now running without geo-redundancy.**
- [ ] A write/read/delete round trip of a known canary object succeeds with the *application's* identity and network path, not an administrator's.
- [ ] Application health checks, queue consumers and background jobs resume. Clients that cache DNS or hold long-lived connections may need time or a controlled restart to move to the new primary. [verify]
- [ ] **Reconcile.** Compare the application-level write log with the account's contents for the exposure window. List what is missing. Replay it from a system of record, or hand the list to the business as a data-loss notice with exact scope.
- [ ] Check features that behave differently after failover (point-in-time restore points reset, change feed, soft delete retention). [verify]
- [ ] Tell stakeholders: time of failover, measured data-loss window, current redundancy, next steps.

**Rebuild redundancy** when the vendor's incident allows: reconfigure the account to a geo-redundant SKU. It re-replicates all data, which takes time and incurs cost, and may require rehydrating archived blobs first. Until it completes, a second regional failure means no secondary. Put an alert on redundancy drift and on Last Sync Time age.

## 8. Rollback and failback

**There is no rollback of an unplanned failover.** Writes that never reached the secondary are gone; promoting the old primary again does not bring them back. Treat the original decision as final and plan *failback* as a separate, ordinary change:

1. Wait for the vendor to declare the original region healthy.
2. Restore geo-redundancy and wait for the initial replication to finish (Last Sync Time current).
3. Rehearse in a non-production account first. Then perform a **planned** failover back, in a quiet window, with both regions available.
4. Verify as in section 7, and record the redundancy state.

The documentation includes a table of the redundancy an account has at each stage; summarized here and to be verified before relying on it:

| Starting redundancy | Scenario | After failover | After re-enabling geo-redundancy | After failback |
|---|---|---|---|---|
| GRS | Planned | GRS | not needed, retained | GRS |
| GZRS | Planned | GRS | not needed, retained | GZRS |
| GRS | Unplanned | LRS | GRS | LRS (re-enable again to restore the original) |
| GZRS | Unplanned | LRS | GRS | ZRS (re-enable again to restore the original) |

## 9. Escalation

| Need | Who |
|---|---|
| Authority to accept data loss | Service owner and data owner, with the incident commander |
| Vendor help, ETA, confirmation of scope | Open a vendor support case at the highest severity your plan allows. What Microsoft can do depends on the support plan. [verify] |
| Application recovery after failover | `team-checkout` on-call, following [SLO burn](slo-burn.md) |
| Compliance or customer notification | Roles defined by the organization's incident policy |

## 10. Post-incident

- **Measure honestly.** Actual RPO = the data actually lost. Actual RTO = impairment start to service restored. Compare with the declared targets in `service.yaml`, and with the tier's evidence requirements in [DR tiering](../dr/tiering.md). A gap is an action item, not an embarrassment.
- **Check for hidden single-region dependencies.** Container registry, secrets store, DNS, CI runners, observability, identity. A failover that works for storage and leaves the app unable to start in the other region is a common finding.
- **Rehearse.** If a planned failover has not been run in a non-production account within the cadence for the tier, schedule it. The [DR test plan](../dr/dr-test-plan.md) is the template.
- **Write the postmortem** in the blameless format; see the [worked example](../postmortems/2026-01-15-pod-kill-checkout.md).

## 11. References

Microsoft Learn (re-read at incident time; behaviour and limits change):

- *Disaster recovery and storage account failover*: <https://learn.microsoft.com/azure/storage/common/storage-disaster-recovery-guidance>
- *Initiate a storage account failover*: <https://learn.microsoft.com/azure/storage/common/storage-initiate-account-failover>
- *Check the Last Sync Time property for a storage account*: <https://learn.microsoft.com/azure/storage/common/last-sync-time-get>
- *Azure Storage redundancy*: <https://learn.microsoft.com/azure/storage/common/storage-redundancy>
- *Azure Region Pairs and Nonpaired Regions*: <https://learn.microsoft.com/azure/reliability/regions-paired>
- *What is Azure Service Health?*: <https://learn.microsoft.com/azure/service-health/overview>
