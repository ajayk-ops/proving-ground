# Standing caveats (read before recommending)

| Option | Protects against | Does not protect against | Watch for |
|---|---|---|---|
| LRS | drive / rack failure in one datacenter | datacenter (zone) loss, region loss | cheapest; the right answer for rebuildable or already-replicated data |
| ZRS | loss of one availability zone in a region | region loss | needs a region with zones; some conversions need a migration request |
| GRS | region loss (async copy to paired region, LRS there) | zone loss in the primary beyond LRS guarantees | secondary not readable until failover; RPO > 0 |
| GZRS | zone loss in primary AND region loss | corruption/deletion (replicated too) | async geo copy; RPO > 0; higher cost |
| RA-GRS / RA-GZRS | as above plus read access to the secondary during a primary outage | writes during outage | application must be coded to read from the secondary endpoint |

Cross-cutting: replication is **not backup**. Deleted or corrupted data replicates. Pair redundancy with
soft delete, versioning/immutability and tested restores. Redundancy choice also changes cost and, for
failover, operational runbooks: link them (`docs/dr/`).

All values above are directional. Numbers (durability nines, SLAs, prices) live in the catalog with a
source URL and a `verified` flag; quote those, not this table.
