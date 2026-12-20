"""Redundancy advisor: catalog facts, decision table, and invariants over the whole input space."""

from __future__ import annotations

import copy
import itertools
import json
import re

import pytest

from pgctl import redundancy

SKUS = ["LRS", "ZRS", "GRS", "GZRS", "RA-GRS", "RA-GZRS"]
LEVELS = list(redundancy.SURVIVE_LEVELS)
BUDGETS = list(redundancy.BUDGET_PRIORITIES)
RPOS = [None, 0, 5, 14.9, 15, 60, 1440]


def req(survive, read=False, rpo=None, budget="balanced"):
    return {
        "survive": survive,
        "read_during_regional_outage": read,
        "rpo_minutes": rpo,
        "budget_priority": budget,
    }


# --------------------------------------------------------------------- catalog


def test_catalog_covers_exactly_the_six_skus():
    assert list(redundancy.CATALOG) == SKUS


@pytest.mark.parametrize(
    ("sku", "nines"),
    [("LRS", 11), ("ZRS", 12), ("GRS", 16), ("GZRS", 16), ("RA-GRS", 16), ("RA-GZRS", 16)],
)
def test_durability_nines_match_microsoft_learn(sku, nines):
    assert redundancy.CATALOG[sku]["durability_nines"] == nines


@pytest.mark.parametrize(
    ("sku", "node", "zone", "region", "read"),
    [
        # Transcribed from Learn's "durability and availability by outage scenario" table.
        ("LRS", "yes", "no", "no", False),
        ("ZRS", "yes", "yes", "no", False),
        ("GRS", "yes", "after_failover", "after_failover", False),
        ("GZRS", "yes", "yes", "after_failover", False),
        ("RA-GRS", "yes", "after_failover", "after_failover", True),
        ("RA-GZRS", "yes", "yes", "after_failover", True),
    ],
)
def test_outage_scenario_table(sku, node, zone, region, read):
    entry = redundancy.CATALOG[sku]
    assert entry["survives"] == {"node": node, "zone": zone, "region": region}
    assert entry["read_secondary"] is read


def test_catalog_geo_and_zone_structure():
    for sku, entry in redundancy.CATALOG.items():
        assert entry["secondary_region"] is sku.endswith(("GRS", "GZRS"))
        assert entry["read_secondary"] == sku.startswith("RA-")
        assert (entry["replication_to_secondary"] == "asynchronous") is entry["secondary_region"]
        assert entry["zones"] == (3 if "Z" in sku else 1)


def test_read_access_improves_read_availability_only():
    # Learn: RA-GRS / RA-GZRS read availability is at least 99.99%, writes stay at 99.9%.
    for sku in SKUS:
        entry = redundancy.CATALOG[sku]
        assert entry["availability_write_pct"] == 99.9
        assert entry["availability_read_pct"] == (99.99 if sku.startswith("RA-") else 99.9)


def test_every_entry_cites_a_learn_page_and_states_its_verification():
    for sku, entry in redundancy.CATALOG.items():
        assert entry["source_url"].startswith("https://learn.microsoft.com/en-us/azure/storage/")
        assert entry["source_url"] in entry["source_urls"]
        assert entry["verified"] is True, sku
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", entry["verified_on"])
        assert entry["verified_via"]
        assert "relative_cost" in entry["unverified_fields"]  # honesty: cost order is directional


def test_only_lrs_is_known_to_be_cheapest():
    costs = {sku: entry["relative_cost"] for sku, entry in redundancy.CATALOG.items()}
    assert min(costs, key=costs.get) == "LRS"
    assert len(set(costs.values())) == len(costs)  # a strict ordinal rank


def test_geo_entries_describe_async_replication_and_failover_honestly():
    for sku in ("GRS", "GZRS", "RA-GRS", "RA-GZRS"):
        entry = redundancy.CATALOG[sku]
        assert "asynchronously" in entry["geo_replication_note"]
        assert "no SLA" in entry["geo_replication_note"]
        assert "Last Sync Time" in entry["geo_replication_note"]
        assert "data loss" in entry["failover_note"]
        assert "Microsoft-managed" in entry["failover_note"]


def test_geo_priority_replication_facts():
    gpr = redundancy.GEO_PRIORITY_REPLICATION
    assert gpr["lag_bound_minutes"] == 15
    assert gpr["sla_pct_of_billing_month"] == 99.0
    assert gpr["named_for"] == ["GRS", "GZRS"]
    assert gpr["source_url"].endswith("storage-redundancy-priority-replication")


# ------------------------------------------------------------ decision table

DECISIONS = [
    # (survive, read, budget, expected SKU) - hand-derived from the rules in the module docstring
    ("node", False, "low", "LRS"),
    ("node", False, "balanced", "LRS"),
    ("node", False, "high_resilience", "ZRS"),  # one failure domain beyond the ask
    ("zone", False, "low", "ZRS"),
    ("zone", False, "balanced", "ZRS"),
    ("zone", False, "high_resilience", "GZRS"),
    ("region", False, "low", "GRS"),
    ("region", False, "balanced", "GZRS"),  # zone-redundant primary avoids failover for a DC loss
    ("region", False, "high_resilience", "GZRS"),
    ("region", True, "low", "RA-GRS"),
    ("region", True, "balanced", "RA-GZRS"),
    ("region", True, "high_resilience", "RA-GZRS"),
    ("zone", True, "low", "RA-GRS"),  # reading during a regional outage implies surviving it
    ("node", True, "balanced", "RA-GZRS"),
]


@pytest.mark.parametrize(("survive", "read", "budget", "expected"), DECISIONS)
def test_decision_table(survive, read, budget, expected):
    assert redundancy.advise(req(survive, read, None, budget))["recommended"] == expected


def test_brief_example_region_read_rpo15_balanced():
    result = redundancy.advise(req("region", read=True, rpo=15, budget="balanced"))
    assert result["recommended"] == "RA-GZRS"
    assert result["rpo_assessment"]["status"] == "conditional"
    assert any("Geo priority replication" in w for w in result["warnings"])
    # Learn names only GRS and GZRS for geo priority replication; the advisor must say so.
    assert any("RA-GRS or RA-GZRS" in w for w in result["warnings"])
    ids = [rule["id"] for rule in result["rules_fired"]]
    assert ids == [
        "SURVIVE-REGION",
        "READ-SECONDARY",
        "COST-CHEAPEST",
        "PREFER-ZONAL-PRIMARY",
        "RPO-CONDITIONAL",
    ]


def test_read_requirement_escalates_survive_level_and_says_so():
    result = redundancy.advise(req("zone", read=True))
    assert result["requirements"]["survive"] == "zone"
    assert result["requirements"]["survive_effective"] == "region"
    assert "READ-IMPLIES-REGION" in [rule["id"] for rule in result["rules_fired"]]


def test_low_budget_skips_the_zonal_upgrade():
    ids = [r["id"] for r in redundancy.advise(req("region", budget="low"))["rules_fired"]]
    assert "PREFER-ZONAL-PRIMARY" not in ids
    assert "BUDGET-LOW" in ids


def test_high_resilience_never_adds_read_access_unrequested():
    for level in LEVELS:
        assert not redundancy.advise(req(level, budget="high_resilience"))[
            "recommended"
        ].startswith("RA-")


# -------------------------------------------------------------- RPO handling


@pytest.mark.parametrize("rpo", [0, 1, 5, 14.9])
def test_rpo_tighter_than_any_published_bound_warns_explicitly(rpo):
    result = redundancy.advise(req("region", rpo=rpo))
    assert result["rpo_assessment"]["status"] == "not_guaranteed"
    assert result["warnings"]
    assert "tighter than the strongest published bound" in result["warnings"][0]
    assert "RPO-NOT-GUARANTEED" in [r["id"] for r in result["rules_fired"]]
    assert redundancy.SOURCES["geo_priority"] in result["sources"]


@pytest.mark.parametrize("rpo", [15, 30, 1440])
def test_rpo_at_or_above_15_minutes_is_conditional_on_geo_priority_replication(rpo):
    result = redundancy.advise(req("region", rpo=rpo))
    assert result["rpo_assessment"]["status"] == "conditional"
    assert "unbounded" in result["rpo_assessment"]["detail"]
    assert "block blobs only" in result["rpo_assessment"]["detail"]


@pytest.mark.parametrize("level", ["node", "zone"])
@pytest.mark.parametrize("rpo", [0, 5])
def test_rpo_is_met_below_region_level_because_replication_is_synchronous(level, rpo):
    result = redundancy.advise(req(level, rpo=rpo, budget="low"))
    assert result["rpo_assessment"]["status"] == "met"
    assert result["warnings"] == []


def test_rpo_met_note_mentions_residual_regional_risk_when_a_secondary_is_included():
    result = redundancy.advise(req("zone", rpo=0, budget="high_resilience"))
    assert result["recommended"] == "GZRS"
    assert result["rpo_assessment"]["status"] == "met"
    assert "RPO > 0" in result["rpo_assessment"]["detail"]


def test_unspecified_rpo_adds_no_rpo_rule():
    result = redundancy.advise(req("region"))
    assert result["rpo_assessment"]["status"] == "unspecified"
    assert not any(r["id"].startswith("RPO-") for r in result["rules_fired"])


# ------------------------------------------------- invariants over the full grid

GRID = list(itertools.product(LEVELS, [False, True], RPOS, BUDGETS))


@pytest.mark.parametrize(("survive", "read", "rpo", "budget"), GRID)
def test_invariants_hold_for_every_requirement_combination(survive, read, rpo, budget):
    result = redundancy.advise(req(survive, read, rpo, budget))
    chosen = result["recommended"]
    entry = redundancy.CATALOG[chosen]
    effective = result["requirements"]["survive_effective"]

    # Never recommend a SKU that cannot meet the stated survive level.
    assert entry["survives"][survive] != "no"
    assert entry["survives"][effective] != "no"
    # RA-* if and only if the application must read during a regional outage.
    assert chosen.startswith("RA-") is read
    assert entry["read_secondary"] is read
    # Reading from a secondary can only be asked of a regional design.
    assert effective == ("region" if read else survive)
    # Partition: every SKU is exactly one of recommended / alternative / rejected.
    alternatives = [a["sku"] for a in result["alternatives"]]
    rejected = [r["sku"] for r in result["rejected"]]
    assert sorted([chosen, *alternatives, *rejected]) == sorted(SKUS)
    # Alternatives genuinely meet the requirements; rejected ones genuinely do not.
    for sku in alternatives:
        assert redundancy.CATALOG[sku]["survives"][effective] != "no"
        assert redundancy.CATALOG[sku]["read_secondary"] or not read
    for item in result["rejected"]:
        other = redundancy.CATALOG[item["sku"]]
        assert other["survives"][effective] == "no" or (read and not other["read_secondary"])
        assert item["reason"]
    # Transparency: every decision lists the rules that fired, and cites sources.
    assert result["rules_fired"]
    assert result["rationale"] == [f"{r['id']}: {r['effect']}" for r in result["rules_fired"]]
    assert result["sources"]
    assert all(url.startswith("https://learn.microsoft.com/") for url in result["sources"])
    assert len(set(result["sources"])) == len(result["sources"])
    assert result["tradeoffs"]
    assert result["facts"] == entry
    # Geo-replication always carries the async / failover caveats.
    if entry["secondary_region"]:
        assert any("asynchronous" in t for t in result["tradeoffs"])
        assert any("failover" in t for t in result["tradeoffs"])
    # An RPO tighter than the strongest published bound at region level must warn.
    if effective == "region" and rpo is not None and rpo < 15:
        assert result["warnings"]
    # Low budget means no more expensive than any alternative that also meets the requirements.
    if budget == "low":
        assert all(entry["relative_cost"] <= a["relative_cost"] for a in result["alternatives"])
    # The result must be plain data.
    assert json.loads(json.dumps(result)) == result


def test_advise_is_deterministic():
    request = req("region", True, 15, "balanced")
    assert redundancy.advise(request) == redundancy.advise(request)


def test_advise_does_not_expose_or_mutate_the_catalog():
    before = copy.deepcopy(redundancy.CATALOG)
    result = redundancy.advise(req("region", True, 15))
    result["facts"]["durability_nines"] = 0
    result["facts"]["limitations"].append("tampered")
    assert before == redundancy.CATALOG


def test_requirement_dict_is_not_mutated():
    request = req("zone", True, 15, "low")
    snapshot = copy.deepcopy(request)
    redundancy.advise(request)
    assert request == snapshot


def test_defaults_apply_when_optional_keys_are_omitted():
    assert redundancy.advise({"survive": "region"}) == redundancy.advise(req("region"))


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    ("bad", "match"),
    [
        ({}, "survive"),
        ({"survive": "galaxy"}, "survive"),
        ({"survive": None}, "survive"),
        ({"survive": "region", "read_during_regional_outage": "yes"}, "bool"),
        ({"survive": "region", "rpo_minutes": -1}, "rpo_minutes"),
        ({"survive": "region", "rpo_minutes": True}, "rpo_minutes"),
        ({"survive": "region", "rpo_minutes": "15"}, "rpo_minutes"),
        ({"survive": "region", "rpo_minutes": float("nan")}, "rpo_minutes"),
        ({"survive": "region", "rpo_minutes": float("inf")}, "rpo_minutes"),
        ({"survive": "region", "budget_priority": "yolo"}, "budget_priority"),
        ({"survive": "region", "rpo": 15}, "unknown requirement key"),  # typo guard
        ("region", "dict"),
        (None, "dict"),
    ],
)
def test_advise_rejects_bad_requirements(bad, match):
    with pytest.raises(ValueError, match=match):
        redundancy.advise(bad)
