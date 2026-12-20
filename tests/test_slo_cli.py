"""`pgctl slo ...` commands, driven through register() on a throwaway parser."""

from __future__ import annotations

import argparse
import json

import pytest
import yaml

from pgctl import slo
from tests.test_slo_rules import SERVICE


def run(capsys, *argv):
    parser = argparse.ArgumentParser(prog="pgctl")
    slo.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(["slo", *argv])
    code = args.func(args)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture(name="service_file")
def _service_file(tmp_path):
    path = tmp_path / "service.yaml"
    path.write_text(yaml.safe_dump(SERVICE), encoding="utf-8")
    return path


def test_budget_text(capsys):
    code, out, _ = run(capsys, "budget", "--objective", "99.9", "--window", "30d")
    assert code == 0
    assert "43m 12s" in out
    assert "43.2 minutes" in out
    assert "0.1% of events" in out


def test_budget_json(capsys):
    code, out, _ = run(capsys, "budget", "--objective", "99.9", "--format", "json")
    assert code == 0
    assert json.loads(out) == {
        "objective_pct": 99.9,
        "window_days": 30,
        "budget_ratio": 0.001,
        "budget_minutes": 43.2,
        "allowed_downtime_per_window": "43m 12s",
    }


def test_burn_text_reports_rate_exhaustion_and_policy_rows(capsys):
    code, out, _ = run(capsys, "burn", "--error-ratio", "0.01", "--objective", "99.9")
    assert code == 0
    assert "Burn rate:    10x" in out
    assert "Budget gone:  3d" in out
    lines = {line.split()[1]: line for line in out.splitlines() if line.startswith("  ")}
    assert lines["14.4x"].endswith("below")  # 10x is under the 14.4x page threshold
    assert lines["6x"].endswith("above")


def test_burn_json(capsys):
    code, out, _ = run(
        capsys, "burn", "--error-ratio", "0.0144", "--objective", "99.9", "--format", "json"
    )
    payload = json.loads(out)
    assert code == 0
    assert payload["burn_rate"] == pytest.approx(14.4)
    assert [row["exceeded"] for row in payload["policy"]] == [False, True, True, True]  # strict >


def test_burn_with_zero_errors_never_exhausts(capsys):
    code, out, _ = run(capsys, "burn", "--error-ratio", "0", "--objective", "99.9")
    assert code == 0
    assert "never" in out


def test_simulate_text_lists_when_alerts_would_first_fire(capsys):
    code, out, _ = run(
        capsys, "simulate", "--objective", "99.9", "--error-ratio", "0.02", "--duration", "30m"
    )
    assert code == 0
    assert "Burn rate:             20x" in out
    assert "1.39% of the 30d budget" in out
    assert "Would fire if the outage continued" in out
    assert "14.4x over 1h/5m  first fires at +43m 12s" in out
    assert "Fire within" not in out


def test_simulate_text_when_alerts_fire_within_the_duration(capsys):
    code, out, _ = run(
        capsys, "simulate", "--objective", "99.9", "--error-ratio", "0.2", "--duration", "2h"
    )
    assert code == 0
    assert "Fire within the 2h:" in out
    assert "first fires at +4m 19s" in out


def test_simulate_quiet_case(capsys):
    code, out, _ = run(
        capsys, "simulate", "--objective", "99.9", "--error-ratio", "0.0005", "--duration", "1h"
    )
    assert code == 0
    assert "none would fire" in out


def test_simulate_json(capsys):
    code, out, _ = run(
        capsys,
        "simulate",
        "--objective",
        "99.9",
        "--error-ratio",
        "0.02",
        "--duration",
        "30m",
        "--format",
        "json",
    )
    payload = json.loads(out)
    assert code == 0
    assert payload["burn_rate"] == pytest.approx(20)
    assert payload["alerts"][0]["first_fire_minutes"] == pytest.approx(43.2)


def test_nines_text_and_json(capsys):
    code, out, _ = run(capsys, "nines")
    assert code == 0
    assert "99.999" in out
    assert "8h 45m 36s" in out
    code, out, _ = run(capsys, "nines", "--format", "json")
    assert [row["availability_pct"] for row in json.loads(out)] == [
        99.0,
        99.5,
        99.9,
        99.95,
        99.99,
        99.999,
    ]


def test_gen_to_stdout_is_valid_rule_yaml(capsys, service_file):
    code, out, _ = run(capsys, "gen", str(service_file))
    assert code == 0
    assert yaml.safe_load(out) == slo.generate_rules(SERVICE)


def test_gen_to_file(capsys, service_file, tmp_path):
    target = tmp_path / "rules.yaml"
    code, out, err = run(capsys, "gen", str(service_file), "--out", str(target))
    assert code == 0
    assert out == ""
    assert "wrote" in err
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == slo.generate_rules(SERVICE)


def test_gen_runbook_base_url(capsys, service_file):
    _, out, _ = run(
        capsys, "gen", str(service_file), "--runbook-base-url", "https://docs.example.com"
    )
    assert "runbook_url: https://docs.example.com/docs/runbooks/slo-burn.md" in out


@pytest.mark.parametrize(
    "argv",
    [
        ("budget", "--objective", "100"),
        ("budget", "--objective", "99.9", "--window", "forever"),
        ("burn", "--error-ratio", "2", "--objective", "99.9"),
        ("simulate", "--objective", "99.9", "--error-ratio", "0.1", "--duration", "soon"),
        ("gen", "/nonexistent/service.yaml"),
    ],
)
def test_bad_input_exits_2_with_one_line_error(capsys, argv):
    code, out, err = run(capsys, *argv)
    assert code == 2
    assert out == ""
    assert err.startswith("error: ")
    assert "Traceback" not in err


def test_gen_with_invalid_yaml_exits_2(capsys, tmp_path):
    path = tmp_path / "broken.yaml"
    path.write_text("a: [unclosed\n", encoding="utf-8")
    code, _, err = run(capsys, "gen", str(path))
    assert code == 2
    assert err.startswith("error: ")


def test_missing_required_argument_is_an_argparse_usage_error(capsys):
    with pytest.raises(SystemExit) as exit_info:
        run(capsys, "budget")
    assert exit_info.value.code == 2
