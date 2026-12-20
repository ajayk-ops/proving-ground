"""Drive scripts/gameday.sh end to end against a kubectl TEST DOUBLE (fake_kubectl.py).

This checks the script's control flow (steady-state gate, auto-abort, fault cleanup, result JSON).
It does NOT prove anything about a real cluster, Chaos Mesh or Prometheus.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
GAMEDAY = SCRIPTS / "gameday.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash"
)


def run_gameday(
    tmp_path: Path,
    scenario: dict,
    *extra: str,
    experiment: str = "pod-kill",
    context: str = "kind-proving-ground",
    env_extra: dict[str, str] | None = None,
):
    wrapper = tmp_path / "kubectl"
    wrapper.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{SCRIPTS / "tests" / "fake_kubectl.py"}" "$@"\n'
    )
    wrapper.chmod(0o755)
    out = tmp_path / "result.json"
    env = {
        **os.environ,
        "KUBECTL": str(wrapper),
        "FAKE_STATE": str(tmp_path / "state.json"),
        "FAKE_LOG": str(tmp_path / "calls.log"),
        "FAKE_SCENARIO": json.dumps({"baseline_s": 1, **scenario}),
        "BASELINE_SECONDS": "1",
        "COOLDOWN_SECONDS": "1",
        "POLL_SECONDS": "1",
        "FAKE_CONTEXT": context,
        **(env_extra or {}),
    }
    env.pop("GAMEDAY_ALLOW_CONTEXT", None) if not (
        env_extra and "GAMEDAY_ALLOW_CONTEXT" in env_extra
    ) else None
    proc = subprocess.run(  # noqa: S603
        ["bash", str(GAMEDAY), experiment, "--duration", "5", "--out", str(out), *extra],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = [json.loads(line) for line in (tmp_path / "calls.log").read_text().splitlines()]
    state_file = tmp_path / "state.json"  # absent when the script refused before touching anything
    state = json.loads(state_file.read_text()) if state_file.exists() else {"applied": False}
    result = json.loads(out.read_text()) if out.exists() else None
    return proc, result, calls, state


CONTRACT_KEYS = {
    "experiment", "service", "hypothesis", "steady_state", "started", "ended", "injected",
    "observations", "outcome", "impact", "findings", "follow_ups", "synthetic",
}  # fmt: skip


def test_hypothesis_confirmed_when_window_ratio_is_within_threshold(tmp_path) -> None:
    proc, result, _, state = run_gameday(tmp_path, {"base": 0.0, "during": 0.0, "window": 0.0004})
    assert proc.returncode == 0, proc.stderr
    assert set(result) == CONTRACT_KEYS
    assert result["synthetic"] is False
    assert result["outcome"] == "hypothesis_confirmed"
    assert result["follow_ups"] == []
    assert result["steady_state"]["slo"] == "availability"
    assert state["applied"] is False  # fault removed


def test_hypothesis_refuted_when_window_ratio_exceeds_threshold(tmp_path) -> None:
    proc, result, _, _ = run_gameday(tmp_path, {"base": 0.0, "during": 0.004, "window": 0.004})
    assert proc.returncode == 0, (
        proc.stderr
    )  # a refuted hypothesis is a finding, not a script failure
    assert result["outcome"] == "hypothesis_refuted"
    assert result["impact"]["peak_error_ratio"] == pytest.approx(0.004)
    assert result["impact"]["slo_budget_consumed_pct"] > 0
    assert result["follow_ups"][0]["id"] == "AI-1"


def test_auto_abort_removes_the_fault_and_exits_1(tmp_path) -> None:
    proc, result, calls, state = run_gameday(tmp_path, {"base": 0.0, "during": 0.2, "window": 0.2})
    assert proc.returncode == 1
    assert result["outcome"] == "aborted"
    assert any("ABORT" in o["event"] for o in result["observations"])
    assert state["applied"] is False
    assert any("delete" in c and "schedule/shop-api-pod-kill" in c for c in calls)


def test_unhealthy_baseline_refuses_to_inject(tmp_path) -> None:
    proc, result, calls, state = run_gameday(tmp_path, {"base": 0.5, "during": 0.5, "window": 0.5})
    assert proc.returncode == 3
    assert result is None
    assert state["applied"] is False
    assert not any("apply" in c and any("/experiments/" in a for a in c) for c in calls)


def test_no_baseline_data_refuses_to_inject(tmp_path) -> None:
    proc, _, _, state = run_gameday(tmp_path, {"base": 0, "during": 0, "window": 0, "empty": True})
    assert proc.returncode == 3
    assert state["applied"] is False


def test_latency_experiments_use_the_latency_sli(tmp_path) -> None:
    proc, result, calls, _ = run_gameday(
        tmp_path, {"base": 0.0, "during": 0.0, "window": 0.0}, experiment="network-delay"
    )
    assert proc.returncode == 0, proc.stderr
    assert result["steady_state"]["slo"] == "latency"
    queries = [c[2] for c in calls if c[:2] == ["get", "--raw"]]
    assert queries
    assert all("http_request_duration_seconds_bucket" in q for q in queries)


def test_rejects_unknown_experiment_and_bad_numbers(tmp_path) -> None:
    for argv in (
        ["../../etc/passwd"],
        ["pod-kill", "--duration", "abc"],
        ["pod-kill", "--rps", "0"],
    ):
        proc = subprocess.run(  # noqa: S603
            ["bash", str(GAMEDAY), *argv],
            env={**os.environ, "KUBECTL": "true"},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 2, argv


PROD_LIKE = [
    "prod-aks-eastus2",
    "arn:aws:eks:us-east-1:123456789012:cluster/prod",
    "docker-desktop",
    "kind-",
    "",
]


def _mutating_calls(calls: list[list[str]]) -> list[list[str]]:
    return [
        c for c in calls if c[:1] in (["apply"], ["delete"]) or ("delete" in c) or ("apply" in c)
    ]


@pytest.mark.parametrize("context", PROD_LIKE)
def test_refuses_non_kind_contexts_without_touching_the_cluster(tmp_path, context: str) -> None:
    proc, result, calls, state = run_gameday(
        tmp_path, {"base": 0.0, "during": 0.0, "window": 0.0}, context=context
    )
    assert proc.returncode == 2
    assert "refusing" in proc.stderr or "cannot determine" in proc.stderr
    assert result is None
    assert _mutating_calls(calls) == []
    assert state == {"applied": False}


def test_refusal_message_names_the_override(tmp_path) -> None:
    proc, _, _, _ = run_gameday(
        tmp_path, {"base": 0, "during": 0, "window": 0}, context="staging-eu"
    )
    assert proc.returncode == 2
    assert "GAMEDAY_ALLOW_CONTEXT='staging-eu'" in proc.stderr


def test_explicit_override_allows_the_exact_context_only(tmp_path) -> None:
    scenario = {"base": 0.0, "during": 0.0, "window": 0.0}
    ok, result, _, _ = run_gameday(
        tmp_path, scenario, context="staging-eu", env_extra={"GAMEDAY_ALLOW_CONTEXT": "staging-eu"}
    )
    assert ok.returncode == 0, ok.stderr
    assert result["outcome"] == "hypothesis_confirmed"

    other = tmp_path / "mismatch"
    other.mkdir()
    bad, result, calls, _ = run_gameday(
        other,
        scenario,
        context="prod-aks-eastus2",
        env_extra={"GAMEDAY_ALLOW_CONTEXT": "staging-eu"},
    )
    assert bad.returncode == 2
    assert result is None
    assert _mutating_calls(calls) == []


def test_override_does_not_widen_kind_matching(tmp_path) -> None:
    # With an override set only that exact name passes; a different kind- context is refused too.
    proc, _, calls, _ = run_gameday(
        tmp_path,
        {"base": 0, "during": 0, "window": 0},
        context="kind-other",
        env_extra={"GAMEDAY_ALLOW_CONTEXT": "kind-proving-ground"},
    )
    assert proc.returncode == 2
    assert _mutating_calls(calls) == []


def test_every_cluster_call_is_pinned_to_the_checked_context(tmp_path) -> None:
    proc, _, calls, _ = run_gameday(tmp_path, {"base": 0.0, "during": 0.0, "window": 0.0})
    assert proc.returncode == 0, proc.stderr
    pinned = (tmp_path / "calls.log.ctx").read_text().split()
    assert set(pinned) == {"kind-proving-ground"}
    # Everything except the context lookup itself went through --context.
    assert len(pinned) == len([c for c in calls if c[:2] != ["config", "current-context"]])
