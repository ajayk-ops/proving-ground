"""Azure Storage redundancy advisor: a transparent rule table, not a black box.

``CATALOG`` holds facts transcribed from Microsoft Learn ("Azure Storage redundancy" and the
pages it links to).  ``advise()`` maps requirements onto it with a short list of named rules
and returns every rule that fired, so a reviewer can disagree with a specific line instead of
with a verdict.  Generic public-documentation knowledge only; see
``docs/redundancy-advisor.md`` for the decision logic, sources and what could not be verified.

Facts change.  Every entry carries ``source_url``, ``verified`` and ``verified_on``; re-check the
page before using a number in an architecture decision record.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from typing import Any

VERIFIED_ON = "2026-12-19"
VERIFIED_VIA = (
    "WebFetch of the Microsoft Learn pages in SOURCES (answers came from a summarising model "
    "over cached page copies, so re-check against the live page)"
)

_LEARN = "https://learn.microsoft.com/en-us/azure/storage/common"
SOURCES: dict[str, str] = {
    "overview": f"{_LEARN}/storage-redundancy",
    "lrs": f"{_LEARN}/storage-redundancy-lrs",
    "zrs": f"{_LEARN}/storage-redundancy-zrs",
    "grs": f"{_LEARN}/storage-redundancy-grs",
    "failover": f"{_LEARN}/storage-disaster-recovery-guidance",
    "last_sync_time": f"{_LEARN}/last-sync-time-get",
    "geo_priority": f"{_LEARN}/storage-redundancy-priority-replication",
    "copy_counts": (
        "https://learn.microsoft.com/en-us/training/modules/describe-azure-storage-services/"
        "3-redundancy"
    ),
}

YES, NO, AFTER_FAILOVER = "yes", "no", "after_failover"
SURVIVE_LEVELS = ("node", "zone", "region")
BUDGET_PRIORITIES = ("low", "balanced", "high_resilience")

# Optional feature that turns "no promise about replication lag" into a published SLA.
GEO_PRIORITY_REPLICATION: dict[str, Any] = {
    "scope": "block blob data only",
    "lag_bound_minutes": 15,
    "sla_pct_of_billing_month": 99.0,
    "named_for": ["GRS", "GZRS"],
    "extra_cost": "per-GB charge, billed from 2026-01-01 per the Learn page",
    "note": (
        "The Learn page names only GRS and GZRS; it does not say whether RA-GRS or RA-GZRS are "
        "supported. The 15-minute figure is a Last Sync Time bound, not a promise of zero loss."
    ),
    "source_url": SOURCES["geo_priority"],
    "verified": True,
    "verified_on": VERIFIED_ON,
}

_ASYNC_NOTE = (
    "Data is copied asynchronously to a secondary region hundreds of miles away, which is "
    "typically behind the primary. The Learn pages state no SLA or numeric bound for default "
    "replication lag; Last Sync Time is the point up to which data is guaranteed to be on the "
    "secondary. Optional Geo priority replication (blob data) adds a 15-minute Last Sync Time "
    "SLA for 99.0% of the billing month."
)
_FAILOVER_NOTE = (
    "Writes resume on the secondary only after a failover. Customer-managed unplanned failover "
    "usually involves data loss, can leave files and data inconsistent, and converts the account "
    "to LRS in the new primary region. Microsoft-managed failover is reserved for extreme "
    "regional disasters and must not be part of a recovery plan."
)
_GZRS_LIMITS = [
    "A region must support availability zones and have a paired region to offer GZRS.",
    "Customer-managed failover for GZRS/RA-GZRS is supported on general-purpose v2 accounts only.",
    "The archive tier is not supported on ZRS, GZRS or RA-GZRS accounts.",
]
_GRS_LIMITS = [
    "Storage accounts that support premium block blobs do not support geo-redundancy.",
]
_RA_LIMITS = ["Azure Files does not support RA-GRS or RA-GZRS."]


def _sku(**fields: Any) -> dict[str, Any]:
    """Fill the fields every entry shares so each catalog row only states what differs."""
    entry: dict[str, Any] = {
        "verified": True,
        "verified_on": VERIFIED_ON,
        "verified_via": VERIFIED_VIA,
        # Only "LRS is the lowest-cost option" is stated by Learn; the ordering of the rest is a
        # directional heuristic (more replicas, a secondary region and read access all cost more).
        "unverified_fields": ["relative_cost"],
        "replication_to_secondary": None,
        "geo_replication_note": "No secondary region: nothing is replicated outside the primary.",
        "failover_note": "Not applicable: there is no secondary region to fail over to.",
        "availability_write_pct": 99.9,
    }
    entry.update(fields)
    return entry


CATALOG: dict[str, dict[str, Any]] = {
    "LRS": _sku(
        name="Locally redundant storage",
        copies=3,
        copies_note="Three copies within a single datacenter (Learn training module).",
        placement="Single physical datacenter in the primary region.",
        zones=1,
        durability_nines=11,
        secondary_region=False,
        read_secondary=False,
        survives={"node": YES, "zone": NO, "region": NO},
        availability_read_pct=99.9,
        relative_cost=1,
        limitations=[
            "A disaster such as fire or flooding inside the datacenter can lose or make "
            "unavailable all replicas.",
        ],
        source_url=SOURCES["lrs"],
        source_urls=[SOURCES["lrs"], SOURCES["overview"], SOURCES["copy_counts"]],
    ),
    "ZRS": _sku(
        name="Zone-redundant storage",
        copies=None,
        copies_note="Learn states 'three or more availability zones' but no copy count.",
        placement="Synchronous across three or more availability zones in the primary region.",
        zones=3,
        durability_nines=12,
        secondary_region=False,
        read_secondary=False,
        survives={"node": YES, "zone": YES, "region": NO},
        availability_read_pct=99.9,
        relative_cost=2,
        limitations=[
            "By itself ZRS might not protect against a regional disaster that permanently "
            "affects multiple zones.",
            "After a zone failure Azure repoints DNS; clients need retries with exponential "
            "back-off.",
            "Only regions with availability zones offer ZRS.",
            "The archive tier is not supported on ZRS, GZRS or RA-GZRS accounts.",
        ],
        source_url=SOURCES["zrs"],
        source_urls=[SOURCES["zrs"], SOURCES["overview"]],
    ),
    "GRS": _sku(
        name="Geo-redundant storage",
        copies=6,
        copies_note=(
            "Derived: LRS (three copies) in the primary, then asynchronously to a secondary that "
            "is 'also LRS' (Learn training). The reference page gives no copy count."
        ),
        placement=(
            "LRS in the primary region, then asynchronous copy to an LRS secondary region "
            "hundreds of miles away."
        ),
        zones=1,
        durability_nines=16,
        secondary_region=True,
        read_secondary=False,
        replication_to_secondary="asynchronous",
        survives={"node": YES, "zone": AFTER_FAILOVER, "region": AFTER_FAILOVER},
        availability_read_pct=99.9,
        relative_cost=3,
        geo_replication_note=_ASYNC_NOTE,
        failover_note=_FAILOVER_NOTE,
        limitations=list(_GRS_LIMITS),
        source_url=SOURCES["grs"],
        source_urls=[SOURCES["grs"], SOURCES["overview"], SOURCES["failover"]],
    ),
    "GZRS": _sku(
        name="Geo-zone-redundant storage",
        copies=None,
        copies_note="ZRS primary (three or more zones) plus an LRS secondary; no total is given.",
        placement=(
            "ZRS across three or more availability zones in the primary region, then "
            "asynchronous copy to an LRS secondary region."
        ),
        zones=3,
        durability_nines=16,
        secondary_region=True,
        read_secondary=False,
        replication_to_secondary="asynchronous",
        survives={"node": YES, "zone": YES, "region": AFTER_FAILOVER},
        availability_read_pct=99.9,
        relative_cost=4,
        geo_replication_note=_ASYNC_NOTE,
        failover_note=_FAILOVER_NOTE,
        limitations=_GZRS_LIMITS + _GRS_LIMITS,
        source_url=SOURCES["grs"],
        source_urls=[SOURCES["grs"], SOURCES["overview"], SOURCES["failover"]],
    ),
    "RA-GRS": _sku(
        name="Read-access geo-redundant storage",
        copies=6,
        copies_note="Same replicas as GRS; read access is an access mode, not extra copies.",
        placement="As GRS, plus read access to the secondary region.",
        zones=1,
        durability_nines=16,
        secondary_region=True,
        read_secondary=True,
        replication_to_secondary="asynchronous",
        survives={"node": YES, "zone": AFTER_FAILOVER, "region": AFTER_FAILOVER},
        availability_read_pct=99.99,
        relative_cost=5,
        geo_replication_note=_ASYNC_NOTE
        + " Secondary reads are served from the '-secondary' endpoint and can be stale.",
        failover_note=_FAILOVER_NOTE,
        limitations=_GRS_LIMITS + _RA_LIMITS,
        source_url=SOURCES["grs"],
        source_urls=[SOURCES["grs"], SOURCES["overview"], SOURCES["failover"]],
    ),
    "RA-GZRS": _sku(
        name="Read-access geo-zone-redundant storage",
        copies=None,
        copies_note="Same replicas as GZRS; read access is an access mode, not extra copies.",
        placement="As GZRS, plus read access to the secondary region.",
        zones=3,
        durability_nines=16,
        secondary_region=True,
        read_secondary=True,
        replication_to_secondary="asynchronous",
        survives={"node": YES, "zone": YES, "region": AFTER_FAILOVER},
        availability_read_pct=99.99,
        relative_cost=6,
        geo_replication_note=_ASYNC_NOTE
        + " Secondary reads are served from the '-secondary' endpoint and can be stale.",
        failover_note=_FAILOVER_NOTE,
        limitations=_GZRS_LIMITS + _GRS_LIMITS + _RA_LIMITS,
        source_url=SOURCES["grs"],
        source_urls=[SOURCES["grs"], SOURCES["overview"], SOURCES["failover"]],
    ),
}


# --------------------------------------------------------------------------------------
# Requirement handling
# --------------------------------------------------------------------------------------

_REQ_KEYS = {"survive", "read_during_regional_outage", "rpo_minutes", "budget_priority"}


def _normalise(req: dict[str, Any]) -> dict[str, Any]:
    """Validate a requirements dict and fill defaults; unknown keys are errors (typo guard)."""
    if not isinstance(req, dict):
        raise ValueError("requirements must be a dict")
    unknown = sorted(set(req) - _REQ_KEYS)
    if unknown:
        raise ValueError(f"unknown requirement key(s) {unknown}; allowed: {sorted(_REQ_KEYS)}")
    survive = req.get("survive")
    if survive not in SURVIVE_LEVELS:
        raise ValueError(f"survive must be one of {SURVIVE_LEVELS}, got {survive!r}")
    read = req.get("read_during_regional_outage", False)
    if not isinstance(read, bool):
        raise ValueError(f"read_during_regional_outage must be a bool, got {read!r}")
    rpo = req.get("rpo_minutes")
    if rpo is not None and (
        isinstance(rpo, bool)
        or not isinstance(rpo, (int, float))
        or not math.isfinite(rpo)
        or rpo < 0
    ):
        raise ValueError(f"rpo_minutes must be a non-negative number or None, got {rpo!r}")
    budget = req.get("budget_priority", "balanced")
    if budget not in BUDGET_PRIORITIES:
        raise ValueError(f"budget_priority must be one of {BUDGET_PRIORITIES}, got {budget!r}")
    return {
        "survive": survive,
        "read_during_regional_outage": read,
        "rpo_minutes": rpo,
        "budget_priority": budget,
    }


def _meets_survive(sku: str, level: str) -> bool:
    return CATALOG[sku]["survives"][level] != NO


def _eligible(level: str, read: bool) -> list[str]:
    """SKUs able to survive ``level`` (and offer secondary reads if required), cheapest first."""
    names = [
        name
        for name, entry in CATALOG.items()
        if _meets_survive(name, level) and (entry["read_secondary"] or not read)
    ]
    return sorted(names, key=lambda name: CATALOG[name]["relative_cost"])


def _rule(rule_id: str, effect: str) -> dict[str, str]:
    return {"id": rule_id, "effect": effect}


def _pick(level: str, read: bool, fired: list[dict[str, str]], prefer_zonal: bool) -> str:
    """Cheapest eligible SKU, optionally nudged to a zone-redundant primary."""
    candidates = _eligible(level, read)
    choice = candidates[0]
    fired.append(
        _rule(
            "COST-CHEAPEST",
            f"cheapest SKU that survives {level}"
            f"{' with secondary reads' if read else ''}: {choice}",
        )
    )
    if prefer_zonal and CATALOG[choice]["secondary_region"] and CATALOG[choice]["zones"] < 3:
        zonal = next(name for name in candidates if CATALOG[name]["zones"] >= 3)
        fired.append(
            _rule(
                "PREFER-ZONAL-PRIMARY",
                f"{choice} keeps its primary copies in one datacenter, so losing that datacenter "
                f"forces a regional failover (Learn outage table footnote); {zonal} absorbs it "
                "inside the primary region",
            )
        )
        choice = zonal
    return choice


def _compare(name: str, chosen: str, level: str) -> str:
    """One line on how an alternative differs from the recommendation."""
    entry, base = CATALOG[name], CATALOG[chosen]
    diffs = []
    if entry["zones"] > base["zones"]:
        diffs.append("zone-redundant primary")
    if entry["zones"] < base["zones"]:
        diffs.append("primary copies in a single datacenter")
    if entry["secondary_region"] and not base["secondary_region"]:
        diffs.append("adds an asynchronous secondary region")
    if base["secondary_region"] and not entry["secondary_region"]:
        diffs.append("no secondary region")
    if entry["read_secondary"] and not base["read_secondary"]:
        diffs.append("adds read access to the secondary")
    if entry["survives"][level] == AFTER_FAILOVER:
        diffs.append(f"survives a {level} outage only by failing the account over")
    direction = "costlier" if entry["relative_cost"] > base["relative_cost"] else "cheaper"
    return f"{direction}: " + ("; ".join(diffs) if diffs else "equivalent capability")


def _reject_reason(name: str, level: str) -> str:
    if not _meets_survive(name, level):
        return f"cannot survive a {level} outage (Learn outage-scenario table)"
    return "no read access to a secondary region during a regional outage"


def _assess_rpo(chosen: str, rpo: float | None, level: str) -> dict[str, Any]:
    """Judge the RPO target against what the recommendation can promise at the stated level.

    Below region level every replica write is synchronous, so the target is met whatever
    secondary the SKU happens to include.  At region level the secondary is asynchronous and the
    only published bound is the optional Geo priority replication SLA.
    """
    if rpo is None:
        return {"requested_minutes": None, "status": "unspecified", "detail": "No RPO was given."}
    bound = GEO_PRIORITY_REPLICATION["lag_bound_minutes"]
    if level != "region":
        detail = (
            f"A {level}-level failure is absorbed by synchronous replication inside the primary "
            f"region (writes are acknowledged after reaching the replicas), so {chosen} loses no "
            "acknowledged writes in that scenario."
        )
        if CATALOG[chosen]["secondary_region"]:
            detail += " Losing the whole region would still mean RPO > 0 (asynchronous secondary)."
        return {"requested_minutes": rpo, "status": "met", "detail": detail}
    if rpo >= bound:
        return {
            "requested_minutes": rpo,
            "status": "conditional",
            "detail": (
                "Default geo-replication has no published lag bound, so a regional loss can lose "
                f"an unbounded window of writes. Enable Geo priority replication ({bound}-minute "
                f"Last Sync Time SLA for {GEO_PRIORITY_REPLICATION['sla_pct_of_billing_month']}% "
                "of the billing month, block blobs only, extra per-GB cost) to commit to "
                f"{rpo:g} minutes."
            ),
        }
    return {
        "requested_minutes": rpo,
        "status": "not_guaranteed",
        "detail": (
            f"An RPO of {rpo:g} minutes is tighter than the strongest published bound "
            f"({bound}-minute Last Sync Time with Geo priority replication). Geo-replication is "
            "asynchronous, so a regional loss can lose recent writes; no Azure Storage "
            "redundancy option closes that gap. Close it in the application (for example "
            "replicated queues or dual writes with reconciliation) or relax the target."
        ),
    }


def _tradeoffs(chosen: str) -> list[str]:
    entry = CATALOG[chosen]
    notes = [
        f"Cost is directional only (rank {entry['relative_cost']} of {len(CATALOG)}): Learn "
        "states only that LRS is the lowest-cost option; compare prices for your region."
    ]
    if entry["secondary_region"]:
        notes += [
            "Geo-replication is asynchronous, so RPO is greater than zero for the loss of a "
            "region; Last Sync Time tells you, at failover time, how much may be lost.",
            "The secondary is not writable until a failover completes, and unplanned failover "
            "usually loses data and converts the account to LRS; re-establish geo-redundancy "
            "afterwards.",
            "Microsoft-managed failover is for extreme circumstances; plan and rehearse "
            "customer-managed failover instead.",
        ]
        if entry["zones"] < 3:
            notes.append(
                "Primary copies sit in one datacenter: unlike GZRS, a datacenter loss is "
                "handled by a regional failover rather than transparently."
            )
        else:
            notes.append(
                "GZRS combines ZRS in the primary (no data loss on a zone failure) with an "
                "asynchronous LRS secondary; there is no ZRS-in-secondary option."
            )
    if entry["read_secondary"]:
        notes.append(
            "Applications must be written to read from the '-secondary' endpoint and tolerate "
            "stale data; this is not transparent failover."
        )
    return notes


def _rpo_warnings(rpo: dict[str, Any], chosen: str) -> list[str]:
    """Caveats a reader must see even if they skip the rule list."""
    if rpo["status"] == "not_guaranteed":
        return [rpo["detail"]]
    if rpo["status"] != "conditional":
        return []
    warnings = [
        "The RPO target is only met if Geo priority replication is enabled; without it "
        "replication lag is unbounded."
    ]
    if CATALOG[chosen]["read_secondary"]:
        warnings.append(GEO_PRIORITY_REPLICATION["note"])
    return warnings


def _choose(wanted: dict[str, Any], fired: list[dict[str, str]]) -> tuple[str, str]:
    """Apply the survive/read/budget rules; returns (chosen SKU, effective survive level)."""
    level, read = wanted["survive"], wanted["read_during_regional_outage"]
    budget = wanted["budget_priority"]
    if read and level != "region":
        fired.append(
            _rule(
                "READ-IMPLIES-REGION",
                f"reading a secondary during a regional outage needs a secondary region, so the "
                f"survive target was raised from {level} to region",
            )
        )
        level = "region"
    fired.append(
        _rule(
            f"SURVIVE-{level.upper()}",
            f"only SKUs that survive a {level} outage are eligible: "
            + ", ".join(_eligible(level, read=False)),
        )
    )
    if read:
        fired.append(
            _rule(
                "READ-SECONDARY",
                "only RA-GRS and RA-GZRS allow reads from the secondary while the primary region "
                "is down",
            )
        )
    target = level
    if budget == "high_resilience" and level != "region":
        target = SURVIVE_LEVELS[SURVIVE_LEVELS.index(level) + 1]
        fired.append(
            _rule(
                "BUDGET-HIGH-RESILIENCE",
                f"budget priority buys one failure domain beyond the ask: {level} -> {target} "
                "(read access is never added unless requested)",
            )
        )
    chosen = _pick(target, read, fired, prefer_zonal=budget != "low")
    if budget == "low":
        fired.append(_rule("BUDGET-LOW", "no upgrades beyond the cheapest eligible SKU"))
    return chosen, level


def advise(req: dict[str, Any]) -> dict[str, Any]:
    """Recommend an Azure Storage redundancy SKU for the given requirements.

    ``req`` keys: ``survive`` (``node|zone|region``), ``read_during_regional_outage`` (bool),
    ``rpo_minutes`` (number or None) and ``budget_priority`` (``low|balanced|high_resilience``).

    Returns the recommendation plus everything needed to audit it: ``rules_fired``, eligible
    ``alternatives``, ``rejected`` SKUs with reasons, ``rpo_assessment``, ``warnings``,
    ``tradeoffs``, the catalog ``facts`` for the choice, and ``sources``.
    """
    wanted = _normalise(req)
    fired: list[dict[str, str]] = []
    chosen, level = _choose(wanted, fired)
    read = wanted["read_during_regional_outage"]
    rpo = _assess_rpo(chosen, wanted["rpo_minutes"], level)
    if rpo["status"] != "unspecified":
        fired.append(_rule(f"RPO-{rpo['status'].upper().replace('_', '-')}", rpo["detail"]))

    eligible = _eligible(level, read)
    facts = copy.deepcopy(CATALOG[chosen])
    sources = list(dict.fromkeys(facts["source_urls"] + [SOURCES["last_sync_time"]]))
    if rpo["status"] in ("conditional", "not_guaranteed"):
        sources.append(SOURCES["geo_priority"])
    return {
        "recommended": chosen,
        "requirements": {**wanted, "survive_effective": level},
        "alternatives": [
            {
                "sku": name,
                "relative_cost": CATALOG[name]["relative_cost"],
                "note": _compare(name, chosen, level),
            }
            for name in eligible
            if name != chosen
        ],
        "rejected": [
            {"sku": name, "reason": _reject_reason(name, level)}
            for name in CATALOG
            if name not in eligible
        ],
        "rules_fired": fired,
        "rationale": [f"{rule['id']}: {rule['effect']}" for rule in fired],
        "rpo_assessment": rpo,
        "warnings": _rpo_warnings(rpo, chosen),
        "tradeoffs": _tradeoffs(chosen),
        "facts": facts,
        "sources": sources,
    }


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def _text_advice(result: dict[str, Any]) -> str:
    lines = [
        f"Recommended: {result['recommended']} ({result['facts']['name']})",
        "",
        "Rules fired:",
    ]
    lines += [f"  - {line}" for line in result["rationale"]]
    for title, key in (("Warnings", "warnings"), ("Tradeoffs", "tradeoffs")):
        if result[key]:
            lines += ["", f"{title}:"] + [f"  - {line}" for line in result[key]]
    if result["alternatives"]:
        lines += ["", "Other SKUs that also meet the requirements:"]
        lines += [
            f"  - {alt['sku']} (cost rank {alt['relative_cost']}) {alt['note']}"
            for alt in result["alternatives"]
        ]
    if result["rejected"]:
        lines += ["", "Ruled out:"]
        lines += [f"  - {item['sku']}: {item['reason']}" for item in result["rejected"]]
    facts = result["facts"]
    lines += [
        "",
        f"Facts verified on {facts['verified_on']} (verified={facts['verified']}; "
        f"unverified fields: {', '.join(facts['unverified_fields'])}). Sources:",
    ]
    lines += [f"  - {url}" for url in result["sources"]]
    return "\n".join(lines)


def _cmd_advise(args: argparse.Namespace) -> int:
    result = advise(
        {
            "survive": args.survive,
            "read_during_regional_outage": args.read_secondary,
            "rpo_minutes": args.rpo,
            "budget_priority": args.budget,
        }
    )
    print(json.dumps(result, indent=2) if args.format == "json" else _text_advice(result))
    return 0


def _matrix_rows() -> list[dict[str, Any]]:
    return [
        {
            "sku": name,
            "copies": entry["copies"],
            "zones": entry["zones"],
            "durability_nines": entry["durability_nines"],
            "survive_node": entry["survives"]["node"],
            "survive_zone": entry["survives"]["zone"],
            "survive_region": entry["survives"]["region"],
            "read_secondary": entry["read_secondary"],
            "read_availability_pct": entry["availability_read_pct"],
            "relative_cost": entry["relative_cost"],
            "verified": entry["verified"],
        }
        for name, entry in CATALOG.items()
    ]


def _cmd_matrix(args: argparse.Namespace) -> int:
    rows = _matrix_rows()
    if args.format == "json":
        print(json.dumps(rows, indent=2))
        return 0
    header = (
        "SKU",
        "Copies",
        "Zones",
        "9s",
        "Node",
        "Zone",
        "Region",
        "ReadSec",
        "Cost",
        "Verified",
    )
    table = [header] + [
        (
            row["sku"],
            "n/a" if row["copies"] is None else str(row["copies"]),
            str(row["zones"]),
            str(row["durability_nines"]),
            row["survive_node"],
            row["survive_zone"],
            row["survive_region"],
            "yes" if row["read_secondary"] else "no",
            str(row["relative_cost"]),
            "yes" if row["verified"] else "no",
        )
        for row in rows
    ]
    widths = [max(len(line[col]) for line in table) for col in range(len(header))]
    for line in table:
        print(
            "  ".join(cell.ljust(width) for cell, width in zip(line, widths, strict=True)).rstrip()
        )
    print(
        "\nzones = minimum availability zones holding primary replicas. 'after_failover' means the "
        "scenario is survivable only by failing the account over (data loss possible)."
        f"\nCost is an ordinal rank, not a multiplier; facts verified {VERIFIED_ON}. "
        f"Source: {SOURCES['overview']}"
    )
    return 0


def _guard(handler: Any) -> Any:
    def wrapped(args: argparse.Namespace) -> int:
        try:
            return handler(args)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    return wrapped


def register(subparsers: Any) -> None:
    """Add the ``redundancy`` command group (advise, matrix)."""
    group = subparsers.add_parser("redundancy", help="Azure Storage redundancy advisor")
    commands = group.add_subparsers(dest="redundancy_command", required=True, metavar="COMMAND")

    advise_cmd = commands.add_parser("advise", help="recommend a redundancy SKU for requirements")
    advise_cmd.add_argument("--survive", choices=SURVIVE_LEVELS, required=True)
    advise_cmd.add_argument(
        "--read-secondary",
        action="store_true",
        help="applications must keep reading during a regional outage",
    )
    advise_cmd.add_argument("--rpo", type=float, help="recovery point objective in minutes")
    advise_cmd.add_argument("--budget", choices=BUDGET_PRIORITIES, default="balanced")
    advise_cmd.add_argument("--format", choices=("text", "json"), default="text")
    advise_cmd.set_defaults(func=_guard(_cmd_advise))

    matrix = commands.add_parser("matrix", help="compare every SKU side by side")
    matrix.add_argument("--format", choices=("text", "json"), default="text")
    matrix.set_defaults(func=_guard(_cmd_matrix))
