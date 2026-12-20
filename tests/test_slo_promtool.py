"""Semantic check of the generated alerts with ``promtool test rules`` (skipped without promtool).

``test_slo_rules.py`` proves the rule file is well formed and agrees with the Python evaluator.
This module goes one step further when ``promtool`` is on PATH: it feeds synthetic counters
through the real Prometheus rule engine and asserts which alerts fire, including the multiwindow
"reset" behaviour that justifies the short window.  CI without promtool reports these as skipped,
not passed.
"""

from __future__ import annotations

import copy
import shutil
import subprocess

import pytest
import yaml

from pgctl import slo
from tests.test_slo_rules import SERVICE

PROMTOOL = shutil.which("promtool")
pytestmark = pytest.mark.skipif(PROMTOOL is None, reason="promtool not installed")


def _run(*args):
    return subprocess.run(  # noqa: S603 - argv list from a resolved binary path, no shell
        [PROMTOOL, *args], capture_output=True, text=True, check=False
    )


@pytest.fixture(name="rules_file")
def _rules_file(tmp_path):
    service = copy.deepcopy(SERVICE)
    service["spec"]["slos"] = service["spec"]["slos"][:1]  # availability only
    rules = slo.generate_rules(service)
    (tmp_path / "rules.yaml").write_text(slo.dump_rules(rules), encoding="utf-8")
    return tmp_path / "rules.yaml", rules


def test_promtool_accepts_the_generated_rule_file(rules_file):
    path, _ = rules_file
    done = _run("check", "rules", str(path))
    assert done.returncode == 0, done.stdout + done.stderr


def test_alerts_fire_and_reset_as_the_multiwindow_policy_intends(rules_file):
    path, rules = rules_file
    by_name = {r["alert"]: r for r in rules["groups"][0]["rules"] if "alert" in r}

    def firing(name):
        rule = by_name[name]
        return [
            {
                "exp_labels": {"alertname": name, **rule["labels"]},
                "exp_annotations": rule["annotations"],
            }
        ]

    # 1000 good requests per minute throughout; a 5% error burst (about 48x burn on a 99.9% SLO)
    # from minute 10 through minute 59, then clean again.
    unit_test = {
        "rule_files": [path.name],
        "evaluation_interval": "1m",
        "tests": [
            {
                "interval": "1m",
                "input_series": [
                    {
                        "series": 'http_requests_total{service="shop-api",code="200"}',
                        "values": "0+1000x200",
                    },
                    {
                        "series": 'http_requests_total{service="shop-api",code="500"}',
                        "values": "0+0x9 50+50x49 2500+0x140",
                    },
                ],
                "alert_rule_test": [
                    # Before any errors nothing fires.
                    {"eval_time": "5m", "alertname": "SLOBurnRate1h", "exp_alerts": []},
                    # During the burst both page alerts fire.
                    {
                        "eval_time": "40m",
                        "alertname": "SLOBurnRate1h",
                        "exp_alerts": firing("SLOBurnRate1h"),
                    },
                    {
                        "eval_time": "40m",
                        "alertname": "SLOBurnRate6h",
                        "exp_alerts": firing("SLOBurnRate6h"),
                    },
                    # Ten minutes after the burst: the 5m window is clean so the 1h alert has
                    # reset, while the 6h/30m alert still sees errors in its short window.
                    {"eval_time": "70m", "alertname": "SLOBurnRate1h", "exp_alerts": []},
                    {
                        "eval_time": "70m",
                        "alertname": "SLOBurnRate6h",
                        "exp_alerts": firing("SLOBurnRate6h"),
                    },
                ],
            }
        ],
    }
    test_file = path.parent / "unit.yaml"
    test_file.write_text(yaml.safe_dump(unit_test), encoding="utf-8")
    done = _run("test", "rules", str(test_file))
    assert done.returncode == 0, done.stdout + done.stderr
