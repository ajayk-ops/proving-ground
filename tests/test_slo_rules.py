"""Generated Prometheus rule files: structure, semantics, round-trip and input hardening."""

from __future__ import annotations

import copy
import re
from decimal import Decimal

import pytest
import yaml

from pgctl import slo

ERROR_RATIO = (
    'sum(rate(http_requests_total{service="shop-api",code=~"5.."}[{window}])) '
    '/ sum(rate(http_requests_total{service="shop-api"}[{window}]))'
)

SERVICE = {
    "apiVersion": "provingground.dev/v1",
    "kind": "Service",
    "metadata": {"name": "shop-api", "owner": "team-checkout", "tier": 1},
    "spec": {
        "slos": [
            {
                "name": "availability",
                "objective": 99.9,
                "window": "30d",
                "sli": {"errorRatio": ERROR_RATIO},
                "runbook": "docs/runbooks/slo-burn.md",
            },
            {
                "name": "latency",
                "objective": 99.0,
                "window": "30d",
                "sli": {"errorRatio": ERROR_RATIO.replace("5..", "5..|429")},
                "runbook": "docs/runbooks/slo-burn.md",
            },
        ]
    },
}

RECORDING_NAME = re.compile(r"slo:sli_error:ratio_rate\w+")
CLAUSE = re.compile(
    r"slo:sli_error:ratio_rate(?P<window>\w+)\{[^}]*\}\s*>\s*"
    r"\((?P<burn>[\d.]+) \* (?P<budget>[\d.]+)\)"
)


@pytest.fixture(name="rules")
def _rules():
    return slo.generate_rules(copy.deepcopy(SERVICE))


def _alerts(group):
    return [rule for rule in group["rules"] if "alert" in rule]


def _recordings(group):
    return [rule for rule in group["rules"] if "record" in rule]


# ------------------------------------------------------------------ structure


def test_one_group_per_slo_with_all_windows_and_all_policy_alerts(rules):
    assert [g["name"] for g in rules["groups"]] == [
        "slo-shop-api-availability",
        "slo-shop-api-latency",
    ]
    for group in rules["groups"]:
        assert [r["record"] for r in _recordings(group)] == [
            f"slo:sli_error:ratio_rate{w}" for w in ["5m", "30m", "1h", "2h", "6h", "1d", "3d"]
        ]
        assert [a["labels"]["severity"] for a in _alerts(group)] == [
            "page",
            "page",
            "ticket",
            "ticket",
        ]
        assert [a["alert"] for a in _alerts(group)] == [
            f"SLOBurnRate{w}" for w in ("1h", "6h", "1d", "3d")
        ]


def test_recording_rules_come_before_alerts_in_each_group(rules):
    for group in rules["groups"]:
        kinds = ["record" if "record" in rule else "alert" for rule in group["rules"]]
        assert kinds == sorted(kinds, key=lambda kind: kind != "record")


def test_recording_rules_substitute_the_window_and_carry_service_and_slo_labels(rules):
    for rule in _recordings(rules["groups"][0]):
        window = rule["record"].removeprefix("slo:sli_error:ratio_rate")
        assert "{window}" not in rule["expr"]
        assert rule["expr"].count(f"[{window}]") == 2  # numerator and denominator
        assert rule["labels"] == {"service": "shop-api", "slo": "availability"}


def test_every_alert_references_recording_rules_that_exist(rules):
    for group in rules["groups"]:
        recorded = {r["record"] for r in _recordings(group)}
        for alert in _alerts(group):
            referenced = set(RECORDING_NAME.findall(alert["expr"]))
            assert len(referenced) == 2  # exactly the long and the short window
            assert referenced <= recorded


def test_every_expression_has_balanced_brackets(rules):
    for group in rules["groups"]:
        for rule in group["rules"]:
            assert slo.is_balanced(rule["expr"]), rule["expr"]


def test_alert_requires_both_windows_to_exceed_burn_times_budget(rules):
    alert = _alerts(rules["groups"][0])[0]
    clauses = [m.groupdict() for m in CLAUSE.finditer(alert["expr"])]
    assert [(c["window"], c["burn"], c["budget"]) for c in clauses] == [
        ("1h", "14.4", "0.001"),
        ("5m", "14.4", "0.001"),
    ]
    assert re.search(r"\n\s*and\s*\n", alert["expr"])  # AND, not OR


def test_threshold_uses_the_slos_own_objective(rules):
    latency_alert = _alerts(rules["groups"][1])[0]
    assert "(14.4 * 0.01)" in latency_alert["expr"]  # 99.0% -> 1% budget


def test_labels_and_annotations(rules):
    page, _, ticket, _ = _alerts(rules["groups"][0])
    assert page["labels"] == {
        "severity": "page",
        "service": "shop-api",
        "slo": "availability",
        "burn_rate": "14.4",
        "long_window": "1h",
        "short_window": "5m",
        "owner": "team-checkout",
    }
    assert ticket["labels"]["severity"] == "ticket"
    assert page["annotations"]["runbook_url"] == "docs/runbooks/slo-burn.md"
    assert "14.4x" in page["annotations"]["summary"]
    assert "1.44%" in page["annotations"]["description"]
    assert "2% of the error budget" in page["annotations"]["description"]


def test_runbook_base_url_is_joined_and_missing_runbook_is_omitted():
    based = slo.generate_rules(SERVICE, runbook_base_url="https://docs.example.com/")
    assert _alerts(based["groups"][0])[0]["annotations"]["runbook_url"] == (
        "https://docs.example.com/docs/runbooks/slo-burn.md"
    )
    bare = copy.deepcopy(SERVICE)
    del bare["spec"]["slos"][0]["runbook"]
    assert "runbook_url" not in _alerts(slo.generate_rules(bare)["groups"][0])[0]["annotations"]


def test_owner_label_is_optional():
    anonymous = copy.deepcopy(SERVICE)
    del anonymous["metadata"]["owner"]
    assert "owner" not in _alerts(slo.generate_rules(anonymous)["groups"][0])[0]["labels"]


def test_description_percentages_follow_the_slo_window():
    weekly = copy.deepcopy(SERVICE)
    weekly["spec"]["slos"][0]["window"] = "7d"
    description = _alerts(slo.generate_rules(weekly)["groups"][0])[0]["annotations"]["description"]
    assert "over 7d" in description
    assert "spends 8.57% of the error budget" in description  # 14.4 * 1h / 7d


# ------------------------------- generated PromQL agrees with the Python evaluator


def _fires_by_generated_expr(group, observed):
    """Evaluate each alert's PromQL with Decimal arithmetic against observed ratios."""
    fired = []
    for alert in _alerts(group):
        verdicts = []
        for clause in CLAUSE.finditer(alert["expr"]):
            value = observed.get(clause["window"])
            threshold = Decimal(clause["burn"]) * Decimal(clause["budget"])
            verdicts.append(value is not None and Decimal(str(value)) > threshold)
        if all(verdicts):
            fired.append(alert["labels"]["long_window"])
    return fired


@pytest.mark.parametrize("ratio", [0.0, 0.0005, 0.001, 0.002, 0.003, 0.0061, 0.0144, 0.0145, 0.5])
@pytest.mark.parametrize("short_ratio", [0.0, 0.0145, 0.5])
def test_generated_expressions_agree_with_evaluate_alerts(rules, ratio, short_ratio):
    observed = dict.fromkeys(slo.known_windows(), ratio)
    for window in ("5m", "30m", "2h", "6h"):
        observed[window] = short_ratio
    expected = [a["long"] for a in slo.evaluate_alerts({"objective": 99.9}, observed)]
    assert _fires_by_generated_expr(rules["groups"][0], observed) == expected


# ------------------------------------------------------------- YAML round trip


def test_yaml_round_trip_is_lossless(rules):
    text = slo.dump_rules(rules)
    assert yaml.safe_load(text) == rules


def test_yaml_output_is_stable_and_keeps_authored_key_order(rules):
    first = slo.dump_rules(rules)
    assert first == slo.dump_rules(slo.generate_rules(copy.deepcopy(SERVICE)))
    loaded = yaml.safe_load(first)
    group = loaded["groups"][0]
    assert list(group) == ["name", "interval", "rules"]
    assert list(group["rules"][0]) == ["record", "expr", "labels"]
    assert list(_alerts(group)[0]) == ["alert", "expr", "labels", "annotations"]


def test_multiline_promql_is_written_as_a_literal_block(rules):
    assert "expr: |-\n" in slo.dump_rules(rules)


# -------------------------------------------------------------------- is_balanced


@pytest.mark.parametrize(
    ("expr", "ok"),
    [
        ('sum(rate(x{a="b"}[5m]))', True),
        ("", True),
        ('foo{a="(" }', True),  # bracket inside a string is not structural
        ('foo{a="\\""}', True),  # escaped quote does not end the string
        ("sum(rate(x[5m])", False),
        ("sum(rate(x[5m])))", False),
        ('x{a="b"', False),
        ("[(])", False),
        ('foo{a="unterminated}', False),
    ],
)
def test_is_balanced(expr, ok):
    assert slo.is_balanced(expr) is ok


# ------------------------------------------------------------------ validation


def _with(mutator):
    service = copy.deepcopy(SERVICE)
    mutator(service)
    return service


@pytest.mark.parametrize(
    ("mutator", "match"),
    [
        (lambda s: s["spec"].update(slos=[]), "non-empty list"),
        (lambda s: s["spec"].pop("slos"), "non-empty list"),
        (lambda s: s.pop("metadata"), "metadata"),
        (lambda s: s["metadata"].update(name='shop"api'), "metadata.name"),
        (lambda s: s["metadata"].update(name=""), "metadata.name"),
        (lambda s: s["metadata"].update(owner="team checkout"), "metadata.owner"),
        (lambda s: s["spec"]["slos"][0].update(name='x"} or vector(1) #'), "slo name"),
        (lambda s: s["spec"]["slos"][0].update(objective=100), "objective"),
        (lambda s: s["spec"]["slos"][0].update(objective=0), "objective"),
        (lambda s: s["spec"]["slos"][0].update(objective="99.9"), "objective"),
        (lambda s: s["spec"]["slos"][0].update(window="90m"), "whole number of days"),
        (lambda s: s["spec"]["slos"][0].update(window="forever"), "invalid duration"),
        (lambda s: s["spec"]["slos"][0].update(window="1d"), "shorter than the longest alert"),
        (lambda s: s["spec"]["slos"][0]["sli"].update(errorRatio="up"), "{window}"),
        (lambda s: s["spec"]["slos"][0]["sli"].update(errorRatio=""), "non-empty PromQL"),
        (
            lambda s: s["spec"]["slos"][0]["sli"].update(errorRatio="sum(rate(x[{window}])"),
            "unbalanced",
        ),
        (
            lambda s: s["spec"]["slos"][0]["sli"].update(errorRatio="x[{window}]" + "y" * 5000),
            "exceeds",
        ),
        (lambda s: s["spec"]["slos"][0].pop("sli"), "non-empty PromQL"),
        (lambda s: s["spec"]["slos"][0].update(runbook=""), "runbook"),
        (lambda s: s["spec"]["slos"].append("nope"), "mapping"),
        (lambda s: s["spec"]["slos"].append(copy.deepcopy(s["spec"]["slos"][0])), "duplicate"),
    ],
)
def test_generate_rules_rejects_bad_input_with_a_clear_message(mutator, match):
    with pytest.raises(ValueError, match=re.escape(match)):
        slo.generate_rules(_with(mutator))


@pytest.mark.parametrize("bad", [None, [], "service.yaml", 3])
def test_generate_rules_rejects_non_mappings(bad):
    with pytest.raises(ValueError, match="mapping"):
        slo.generate_rules(bad)


@pytest.mark.parametrize("base", ["docs.example.com", "ftp://x", "https://a b", ""])
def test_runbook_base_url_must_be_http(base):
    with pytest.raises(ValueError, match="runbook base URL"):
        slo.generate_rules(SERVICE, runbook_base_url=base)


def test_window_defaults_to_30_days_when_omitted():
    service = copy.deepcopy(SERVICE)
    del service["spec"]["slos"][0]["window"]
    description = _alerts(slo.generate_rules(service)["groups"][0])[0]["annotations"]["description"]
    assert "over 30d" in description


def test_generation_does_not_mutate_its_input():
    service = copy.deepcopy(SERVICE)
    slo.generate_rules(service)
    assert service == SERVICE


# ----------------------------------------------------------- untrusted file loading


def test_load_service_file_round_trips(tmp_path):
    path = tmp_path / "service.yaml"
    path.write_text(yaml.safe_dump(SERVICE), encoding="utf-8")
    assert slo.load_service_file(path) == SERVICE


def test_load_service_file_rejects_aliases(tmp_path):
    path = tmp_path / "bomb.yaml"
    path.write_text("a: &x [1, 2, 3]\nb: *x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="aliases"):
        slo.load_service_file(path)


def test_load_service_file_rejects_deep_nesting(tmp_path):
    path = tmp_path / "deep.yaml"
    path.write_text("[" * 40 + "]" * 40, encoding="utf-8")
    with pytest.raises(ValueError, match="nesting"):
        slo.load_service_file(path)


def test_load_service_file_rejects_oversized_files(tmp_path, monkeypatch):
    path = tmp_path / "big.yaml"
    path.write_text("a: " + "x" * 200, encoding="utf-8")
    monkeypatch.setattr(slo, "MAX_INPUT_BYTES", 100)
    with pytest.raises(ValueError, match="larger than"):
        slo.load_service_file(path)


@pytest.mark.parametrize("text", ["- a\n- b\n", "just a string\n", ""])
def test_load_service_file_requires_a_mapping(tmp_path, text):
    path = tmp_path / "list.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        slo.load_service_file(path)


def test_load_service_file_does_not_construct_python_objects(tmp_path):
    path = tmp_path / "evil.yaml"
    path.write_text("a: !!python/object/apply:os.system ['true']\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        slo.load_service_file(path)
