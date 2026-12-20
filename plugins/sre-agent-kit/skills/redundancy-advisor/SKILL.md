---
name: redundancy-advisor
description: "Recommend an Azure Storage redundancy option (LRS, ZRS, GRS, GZRS, RA-GRS, RA-GZRS) from stated requirements (what must survive: node, zone, region; read access during a regional outage; RPO; budget priority), using the sourced catalog in `pgctl redundancy`. Explains tradeoffs and flags unverified facts. Use for storage account redundancy decisions and migrations (e.g. LRS to ZRS/GZRS), and for reviewing an existing choice."
when_to_use: "Triggers include \"which redundancy\", \"LRS vs ZRS\", \"GRS or GZRS\", \"storage account migration\", \"survive a zone outage\", \"RPO for storage\"."
argument-hint: "<what must survive> [rpo-minutes]"
allowed-tools: Read Grep Glob Bash(pgctl *)
---

# Redundancy advisor

Facts come from the catalog (`pgctl redundancy matrix --format json`), each with a `source_url` and a
`verified` flag. Do not quote durability numbers, SLAs or prices from memory.

## Steps
1. **Elicit requirements** (ask only for what is missing): the failure to survive (`node` | `zone` |
   `region`), whether reads must work during a *regional* outage, the RPO in minutes (or "unknown"), and
   budget priority (`low` | `balanced` | `high_resilience`). Also: is the account hot data, backups, or
   archive? Does a regulation pin data residency to a region pair?
2. **Run the advisor**:
   `pgctl redundancy advise --survive zone --rpo 15 --budget balanced --format json`
   Add `--read-during-regional-outage` where supported (check `pgctl redundancy advise --help`).
3. **Interpret**, do not just relay: recommended SKU, alternatives with why not, rationale rules fired,
   tradeoffs. Use [references/decision-matrix.md](references/decision-matrix.md) for the standing caveats.
4. **State the caveats that decide real outcomes** (see reference): geo-replication is asynchronous, so
   GRS/GZRS RPO is not zero and Microsoft publishes no hard RPO guarantee for the copy; failover is a
   customer-initiated action with consequences (data loss window, secondary becomes LRS after failover until
   re-configured); ZRS protects against zone failure, not region failure; a conversion between some options
   needs a live migration request or a manual copy.
5. **Flag unverified catalog entries** (`verified: false`) and tell the user to confirm on the vendor page
   in `source_url` before committing money or an architecture.
6. **Test the claim**: propose how to verify (a failover drill in a non-production account, a restore
   test, a read-from-secondary test) and hand it to `chaos-gameday`.

## Output
A short decision record: Requirement -> Recommendation -> Alternatives rejected (one line each) -> Tradeoffs
-> Facts used (with `source_url`, `verified`) -> How we will verify -> Review date. Do not recommend a
setting the requirements do not justify; cheaper is a valid answer when the requirement allows it.

## Never
Present a recommendation as certain when `verified` is false; promise zero data loss with
asynchronous replication; recommend changing production accounts directly (hooks and permissions block
cloud CLIs by design: produce a plan for a human).
