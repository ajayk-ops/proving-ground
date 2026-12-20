"""`pgctl redundancy ...` commands, driven through register() on a throwaway parser."""

from __future__ import annotations

import argparse
import json

import pytest

from pgctl import redundancy


def run(capsys, *argv):
    parser = argparse.ArgumentParser(prog="pgctl")
    redundancy.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(["redundancy", *argv])
    code = args.func(args)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_advise_text_for_the_documented_example(capsys):
    code, out, _ = run(
        capsys,
        "advise",
        "--survive",
        "region",
        "--read-secondary",
        "--rpo",
        "15",
        "--budget",
        "balanced",
    )
    assert code == 0
    assert out.startswith("Recommended: RA-GZRS (Read-access geo-zone-redundant storage)")
    for expected in (
        "Rules fired:",
        "Warnings:",
        "Tradeoffs:",
        "Ruled out:",
        "Geo priority replication",
    ):
        assert expected in out
    assert "https://learn.microsoft.com/en-us/azure/storage/common/storage-redundancy-grs" in out
    assert "unverified fields: relative_cost" in out


def test_advise_json_is_machine_readable(capsys):
    code, out, _ = run(capsys, "advise", "--survive", "zone", "--budget", "low", "--format", "json")
    payload = json.loads(out)
    assert code == 0
    assert payload["recommended"] == "ZRS"
    assert payload["requirements"] == {
        "survive": "zone",
        "read_during_regional_outage": False,
        "rpo_minutes": None,
        "budget_priority": "low",
        "survive_effective": "zone",
    }


def test_advise_defaults_to_balanced_budget_and_no_rpo(capsys):
    _, out, _ = run(capsys, "advise", "--survive", "region", "--format", "json")
    payload = json.loads(out)
    assert payload["requirements"]["budget_priority"] == "balanced"
    assert payload["recommended"] == "GZRS"


def test_advise_prints_alternatives_only_when_there_are_any(capsys):
    _, out, _ = run(capsys, "advise", "--survive", "region", "--read-secondary")
    assert "Other SKUs that also meet the requirements:" in out
    assert "RA-GRS (cost rank 5)" in out


def test_invalid_rpo_exits_2_without_a_traceback(capsys):
    code, out, err = run(capsys, "advise", "--survive", "region", "--rpo", "-5")
    assert code == 2
    assert out == ""
    assert err.startswith("error: rpo_minutes")


@pytest.mark.parametrize(
    "argv",
    [
        ("advise",),
        ("advise", "--survive", "planet"),
        ("advise", "--survive", "zone", "--budget", "free"),
    ],
)
def test_argparse_rejects_missing_or_unknown_choices(capsys, argv):
    with pytest.raises(SystemExit) as exit_info:
        run(capsys, *argv)
    assert exit_info.value.code == 2


def test_matrix_text_lists_every_sku_and_the_caveats(capsys):
    code, out, _ = run(capsys, "matrix")
    assert code == 0
    rows = {
        line.split()[0]: line.split()
        for line in out.splitlines()
        if line.split()[:1] in ([sku] for sku in redundancy.CATALOG)
    }
    assert list(rows) == list(redundancy.CATALOG)
    assert rows["LRS"][1:6] == ["3", "1", "11", "yes", "no"]
    assert rows["RA-GZRS"][-3:] == ["yes", "6", "yes"]
    assert "after_failover" in out
    assert "ordinal rank, not a multiplier" in out
    assert redundancy.SOURCES["overview"] in out


def test_matrix_json(capsys):
    code, out, _ = run(capsys, "matrix", "--format", "json")
    rows = json.loads(out)
    assert code == 0
    assert [row["sku"] for row in rows] == list(redundancy.CATALOG)
    assert rows[1] == {
        "sku": "ZRS",
        "copies": None,
        "zones": 3,
        "durability_nines": 12,
        "survive_node": "yes",
        "survive_zone": "yes",
        "survive_region": "no",
        "read_secondary": False,
        "read_availability_pct": 99.9,
        "relative_cost": 2,
        "verified": True,
    }
