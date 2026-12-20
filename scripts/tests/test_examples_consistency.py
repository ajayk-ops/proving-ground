"""Guards against the example estate drifting apart (and proves every shipped file parses)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
EXAMPLES = REPO / "examples" / "shop-api"
INFRA = REPO / "infra"


def _yaml_files(root: Path) -> list[Path]:
    return sorted(
        p
        for p in root.rglob("*")
        if p.suffix in {".yaml", ".yml"} and "node_modules" not in p.parts
    )


ALL_YAML = _yaml_files(EXAMPLES) + _yaml_files(INFRA)
ALL_JSON = sorted(EXAMPLES.rglob("*.json")) + sorted(INFRA.rglob("*.json"))


@pytest.mark.parametrize("path", ALL_YAML, ids=lambda p: str(p.relative_to(REPO)))
def test_yaml_parses(path: Path) -> None:
    docs = [d for d in yaml.safe_load_all(path.read_text()) if d is not None]
    assert docs, f"{path} is empty"


@pytest.mark.parametrize("path", ALL_JSON, ids=lambda p: str(p.relative_to(REPO)))
def test_json_parses(path: Path) -> None:
    json.loads(path.read_text())


def test_prometheusrule_cr_carries_exactly_the_rules_file_groups() -> None:
    rules = yaml.safe_load((EXAMPLES / "after/prometheus/rules.yaml").read_text())
    cr = yaml.safe_load((EXAMPLES / "after/k8s/prometheusrule.yaml").read_text())
    assert cr["spec"]["groups"] == rules["groups"]


def _slo_group(rules: dict, slo_name: str) -> dict:
    return next(g for g in rules["groups"] if g["name"].endswith(f"-{slo_name}"))


def test_recorded_sli_expressions_come_from_service_yaml() -> None:
    service = yaml.safe_load((EXAMPLES / "after/service.yaml").read_text())
    rules = yaml.safe_load((EXAMPLES / "after/prometheus/rules.yaml").read_text())
    for slo in service["spec"]["slos"]:
        group = _slo_group(rules, slo["name"])
        for window in ("5m", "30m", "1h", "2h", "6h", "1d", "3d"):
            rule = next(
                r for r in group["rules"] if r.get("record") == f"slo:sli_error:ratio_rate{window}"
            )
            assert rule["expr"] == slo["sli"]["errorRatio"].replace("{window}", window)


def test_burn_alerts_follow_the_four_tier_policy_for_every_slo() -> None:
    service = yaml.safe_load((EXAMPLES / "after/service.yaml").read_text())
    rules = yaml.safe_load((EXAMPLES / "after/prometheus/rules.yaml").read_text())
    policy = [
        ("page", 14.4, "1h", "5m"),
        ("page", 6, "6h", "30m"),
        ("ticket", 3, "1d", "2h"),
        ("ticket", 1, "3d", "6h"),
    ]
    for slo in service["spec"]["slos"]:
        budget = round(1 - slo["objective"] / 100, 6)
        alerts = [r for r in _slo_group(rules, slo["name"])["rules"] if "alert" in r]
        assert len(alerts) == len(policy)
        for alert, (severity, burn, long_w, short_w) in zip(alerts, policy, strict=True):
            assert alert["labels"]["severity"] == severity
            assert alert["annotations"]["runbook_url"].endswith(slo["runbook"])
            expr = alert["expr"]
            assert f"ratio_rate{long_w}{{" in expr
            assert f"ratio_rate{short_w}{{" in expr
            assert expr.count(f"({burn:g} * {budget:g})") == 2


def test_before_rules_have_no_burn_rate_alerts_and_after_has_runbooks_everywhere() -> None:
    before = yaml.safe_load((EXAMPLES / "before/prometheus/rules.yaml").read_text())
    assert not any(
        "burn" in r.get("alert", "").lower() for g in before["groups"] for r in g["rules"]
    )
    after = yaml.safe_load((EXAMPLES / "after/prometheus/rules.yaml").read_text())
    alerts = [r for g in after["groups"] for r in g["rules"] if "alert" in r]
    assert alerts
    assert all(a["annotations"].get("runbook_url") for a in alerts)


def test_after_dockerfile_is_the_apps_dockerfile() -> None:
    assert (EXAMPLES / "after/Dockerfile").read_text() == (
        REPO / "apps/shop-api/Dockerfile"
    ).read_text()


def test_service_yaml_files_follow_the_contract_envelope() -> None:
    for variant in ("before", "after"):
        doc = yaml.safe_load((EXAMPLES / variant / "service.yaml").read_text())
        assert doc["apiVersion"] == "provingground.dev/v1"
        assert doc["kind"] == "Service"
        assert doc["metadata"]["name"] == "shop-api"
        assert doc["spec"]["dataClassification"] in {
            "public",
            "internal",
            "confidential",
            "restricted",
        }


def test_example_result_matches_the_contract_shape() -> None:
    result = json.loads((INFRA / "chaos/results/example-pod-kill.json").read_text())
    assert result["synthetic"] is True
    required = {
        "experiment", "service", "hypothesis", "steady_state", "started", "ended", "injected",
        "observations", "outcome", "impact", "findings", "follow_ups",
    }  # fmt: skip
    assert required <= set(result)
    assert result["outcome"] in {"hypothesis_confirmed", "hypothesis_refuted", "aborted"}
    assert set(result["impact"]) == {
        "peak_error_ratio",
        "duration_minutes",
        "slo_budget_consumed_pct",
    }
    for item in result["follow_ups"]:
        assert {"id", "type", "summary", "owner_role", "due", "priority"} <= set(item)
        assert item["type"] in {"prevent", "detect", "mitigate", "process"}
