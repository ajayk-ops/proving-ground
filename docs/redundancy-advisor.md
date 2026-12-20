# Azure Storage redundancy advisor

`pgctl redundancy` maps a handful of resilience requirements onto the six Azure Storage redundancy
options (LRS, ZRS, GRS, GZRS, RA-GRS, RA-GZRS). It is a small rule table over documented facts, not
a recommendation engine: every answer lists the rules that produced it, the alternatives it passed
over, the SKUs it ruled out and why, and the Microsoft Learn pages the facts come from. The code is
`src/pgctl/redundancy.py`; the tests are `tests/test_redundancy*.py`.

Everything here is generic public-documentation knowledge. There is no organisation-specific
tiering and no pricing model.

```
pgctl redundancy advise --survive region --read-secondary --rpo 15 --budget balanced
pgctl redundancy advise --survive zone --budget low --format json
pgctl redundancy matrix
```

## 1. The facts (`CATALOG`)

Verified against Microsoft Learn on 2026-12-19 (see section 5 for how, and what that does and does
not prove).

| SKU | Primary region | Secondary region | Durability (over a year) | Survives node | Survives zone (datacenter) | Survives region | Read the secondary |
|---|---|---|---|---|---|---|---|
| LRS | one datacenter, 3 copies | none | at least 11 nines | yes | no | no | no |
| ZRS | synchronous across 3+ availability zones | none | at least 12 nines | yes | yes | no | no |
| GRS | LRS | asynchronous copy, LRS | at least 16 nines | yes | after failover | after failover | no |
| GZRS | ZRS | asynchronous copy, LRS | at least 16 nines | yes | yes | after failover | no |
| RA-GRS | as GRS | as GRS | at least 16 nines | yes | after failover | after failover | **yes** |
| RA-GZRS | as GZRS | as GZRS | at least 16 nines | yes | yes | after failover | **yes** |

"After failover" is the footnote on Learn's *durability and availability by outage scenario* table:
for the geo options, "account failover is required to restore write availability if the primary
region becomes unavailable". It is not the same thing as surviving transparently, and the advisor
keeps the distinction (`yes` / `no` / `after_failover`).

Other facts recorded per entry: read availability at least 99.99% for RA-GRS and RA-GZRS versus at
least 99.9% for the others (hot tier), write availability at least 99.9%; the replica
placement text; limitations (for example the archive tier is not supported on ZRS, GZRS or RA-GZRS;
Azure Files does not support RA-GRS or RA-GZRS; accounts that support premium block blobs do not
support geo-redundancy; GZRS needs a region with availability zones and a paired region).

### What Learn says about asynchronous geo-replication

- The copy to the secondary region is asynchronous, so a failure of the primary region can lose
  recent writes. The interval between the latest primary write and the latest secondary write is the
  RPO.
- The pages consulted state **no SLA or numeric bound for default replication lag**. They say the
  secondary is typically behind the primary, and that the *Last Sync Time* property is the point up
  to which data is guaranteed to be on the secondary; data written after it may be lost on failover.
- **Geo priority replication** is an opt-in feature that does carry an SLA: Last Sync Time for
  block blob data stays 15 minutes or less for 99.0% of the billing month. It has a per-GB charge,
  covers block blobs only, and an unplanned failover disables it. The Learn page names GRS and GZRS;
  it does not say whether RA-GRS or RA-GZRS are supported, so the advisor says to verify that.
- **Failover.** Customer-managed planned failover is for testing and loses no data if both regions
  stay available. Customer-managed unplanned failover usually involves data loss, can leave data
  inconsistent, and converts the account to LRS in the new primary region. Microsoft-managed failover
  is reserved for extreme regional disasters and Learn says not to rely on it. LRS and ZRS have no
  failover option.

## 2. Decision logic

Input (`advise(req)`; unknown keys are rejected so a typo cannot silently fall back to a default):

| Key | Values | Default |
|---|---|---|
| `survive` | `node`, `zone`, `region` | required |
| `read_during_regional_outage` | bool | `False` |
| `rpo_minutes` | number >= 0 or `None` | `None` |
| `budget_priority` | `low`, `balanced`, `high_resilience` | `balanced` |

Rules, in the order they are applied. The ids appear in `rules_fired` and in the text output.

1. **`READ-IMPLIES-REGION`.** Reading a secondary during a regional outage needs a secondary
   region, so a `node` or `zone` target is raised to `region` and the result says so.
2. **`SURVIVE-<LEVEL>`.** Only SKUs whose outage-scenario cell is not `no` are eligible.
3. **`READ-SECONDARY`.** If reads must continue, only RA-GRS and RA-GZRS are eligible.
4. **`BUDGET-HIGH-RESILIENCE`.** Raises the survive target by one failure domain
   (`node` -> `zone` -> `region`) before choosing; at `region` it changes nothing. It never adds read
   access that was not requested.
5. **`COST-CHEAPEST`.** Pick the eligible SKU with the lowest cost rank.
6. **`PREFER-ZONAL-PRIMARY`** (`balanced` and `high_resilience`). If the pick is a geo option with
   an LRS primary (GRS, RA-GRS), move to the zone-redundant sibling (GZRS, RA-GZRS). Reason: with an
   LRS primary a datacenter loss is only survivable by failing the whole account over, with possible
   data loss; with ZRS in the primary it is absorbed in-region.
7. **`BUDGET-LOW`.** No upgrades beyond rule 5.
8. **`RPO-*`.** Assess the RPO target (next section).

Decision table (`tests/test_redundancy.py::DECISIONS`, hand-derived):

| survive | read secondary | low | balanced | high_resilience |
|---|---|---|---|---|
| node | no | LRS | LRS | ZRS |
| zone | no | ZRS | ZRS | GZRS |
| region | no | GRS | GZRS | GZRS |
| region (or any, with reads) | yes | RA-GRS | RA-GZRS | RA-GZRS |

### RPO handling

The RPO is judged at the failure level you asked for.

| Requested level | RPO target | Status | Meaning |
|---|---|---|---|
| node, zone | any | `met` | Replication inside the primary region is synchronous: acknowledged writes are on every replica. |
| region | >= 15 min | `conditional` | Default lag has no published bound. Enable Geo priority replication (15-minute Last Sync Time SLA, 99.0% of the month, block blobs only, extra cost) to commit to it. |
| region | < 15 min (including 0) | `not_guaranteed` | Tighter than the strongest published bound. The advisor emits an explicit warning: close the gap in the application or relax the target. |
| any | not given | `unspecified` | No RPO rule fires. |

Note what is *not* claimed: the 15-minute figure is a bound on Last Sync Time, not a promise of
zero loss, and 99.0% of a billing month leaves roughly seven hours in which it may be exceeded.

### Invariants (tested over every combination of 3 levels x read x 7 RPO values x 3 budgets)

- The recommended SKU can survive the stated level; the effective level never drops below it.
- RA-GRS / RA-GZRS are recommended if and only if `read_during_regional_outage` is true.
- RPO tighter than 15 minutes at region level always produces a warning.
- Every SKU is exactly one of recommended, alternative (also meets the requirements) or rejected
  (with a reason); alternatives and rejects are consistent with the catalog.
- With `budget_priority: low` nothing eligible is cheaper than the recommendation.
- Results are deterministic, JSON-serialisable, and never expose the catalog for mutation.

## 3. Worked example

```
$ pgctl redundancy advise --survive region --read-secondary --rpo 15 --budget balanced
Recommended: RA-GZRS (Read-access geo-zone-redundant storage)

Rules fired:
  - SURVIVE-REGION: only SKUs that survive a region outage are eligible: GRS, GZRS, RA-GRS, RA-GZRS
  - READ-SECONDARY: only RA-GRS and RA-GZRS allow reads from the secondary while the primary region is down
  - COST-CHEAPEST: cheapest SKU that survives region with secondary reads: RA-GRS
  - PREFER-ZONAL-PRIMARY: RA-GRS keeps its primary copies in one datacenter, ... RA-GZRS absorbs it inside the primary region
  - RPO-CONDITIONAL: Default geo-replication has no published lag bound, ... Enable Geo priority replication ...
Warnings:
  - The RPO target is only met if Geo priority replication is enabled; without it replication lag is unbounded.
  - The Learn page names only GRS and GZRS; it does not say whether RA-GRS or RA-GZRS are supported. ...
Other SKUs that also meet the requirements:
  - RA-GRS (cost rank 5) cheaper: primary copies in a single datacenter
Ruled out:
  - LRS / ZRS: cannot survive a region outage;  GRS / GZRS: no read access to a secondary region ...
```

(Output abridged; run the command for the full text, tradeoffs and source list, or add
`--format json` for the machine-readable form.)

## 4. Tradeoffs the advisor always states for geo options

- RPO is greater than zero for the loss of a region; Last Sync Time tells you how much at failover
  time.
- The secondary is not writable until a failover completes; unplanned failover usually loses data
  and leaves you on LRS in the new primary region, so geo-redundancy must be re-established.
- Plan and rehearse customer-managed failover. Do not plan around Microsoft-managed failover.
- GRS keeps primary copies in one datacenter; GZRS adds ZRS in the primary. There is no ZRS in the
  secondary (the secondary copy is LRS).
- RA-* means applications must read from the `-secondary` endpoint and tolerate stale data. It is
  not transparent failover. See the
  [storage failover runbook](runbooks/regional-outage-storage-failover.md) for the operational side.

## 5. What is verified, and what is not

Each catalog entry carries `source_url`, `source_urls`, `verified` (bool), `verified_on` and
`unverified_fields`.

**Method.** The Learn pages in section 7 were read with a fetch tool on 2026-12-19. That tool
returns a summarising model's answer over a cached copy of the page, not the raw page (the copies
carried retrieval dates between 2026-10-30 and 2026-12-13). Durability nines were seen on both the
overview and the per-SKU pages; the outage-scenario table, the failover rules and the Geo priority
replication terms were re-fetched with verbatim-quote prompts; read-availability percentages and
the per-SKU limitations came from a single fetch each. The answers are plausible and mutually
consistent, but **re-check against the live pages before putting a number in a design record.**
Learn does not promise to keep these values stable.

**Not verified, and marked as such:**

- `relative_cost`. Learn states only that LRS is the lowest-cost option and gives no multipliers
  (the pricing page renders prices with JavaScript and could not be read). The ordering of the
  other five is a directional heuristic: more replicas, a secondary region and read access cost
  more, and geo-replication data transfer is billed separately. Treat it as a rank, never a ratio,
  and compare real prices for your region and access tier. Every entry lists `relative_cost` in
  `unverified_fields`.
- `copies`. The reference pages give no copy counts. LRS = 3 and GRS = 6 come from Microsoft's
  training module (LRS "three times"; GRS three in the primary plus an LRS secondary, which the
  module calls "also LRS"). ZRS, GZRS and RA-GZRS are `None` because no total is stated.
- Geo priority replication support for RA-GRS / RA-GZRS (not stated on the page).
- Region availability, account-type matrices for every feature, premium and Files-specific rules,
  and exact SLA terms. Read the SLA, not this tool, for contractual numbers.

## 6. Updating the catalog

Change the fact and its `source_urls` together, bump `VERIFIED_ON`, and extend the table-driven
tests; a test fails if an entry loses its Learn source, its `verified_on` date, or the honest
`relative_cost` caveat. If you cannot verify a figure, set `verified` to `False` for that entry and
say why here.

## 7. Sources (Microsoft Learn)

- Azure Storage redundancy - <https://learn.microsoft.com/en-us/azure/storage/common/storage-redundancy>
- Locally redundant storage - <https://learn.microsoft.com/en-us/azure/storage/common/storage-redundancy-lrs>
- Zone-redundant storage - <https://learn.microsoft.com/en-us/azure/storage/common/storage-redundancy-zrs>
- Geo-redundant storage (GRS, GZRS, RA-*) - <https://learn.microsoft.com/en-us/azure/storage/common/storage-redundancy-grs>
- Disaster recovery and storage account failover - <https://learn.microsoft.com/en-us/azure/storage/common/storage-disaster-recovery-guidance>
- Check the Last Sync Time property - <https://learn.microsoft.com/en-us/azure/storage/common/last-sync-time-get>
- Geo priority replication - <https://learn.microsoft.com/en-us/azure/storage/common/storage-redundancy-priority-replication>
- Describe Azure storage redundancy (training module, copy counts) - <https://learn.microsoft.com/en-us/training/modules/describe-azure-storage-services/3-redundancy>
