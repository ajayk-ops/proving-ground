"""Fault injection must be inert unless FAULT_INJECTION=1."""

from __future__ import annotations

import pytest
from conftest import VALID_ORDER

from shop_api.faults import FaultInjector, FaultsDisabledError, FaultState, InjectedError, validate


def test_disabled_by_default() -> None:
    assert FaultInjector().enabled is False


def test_disabled_injector_ignores_initial_state_and_does_nothing() -> None:
    slept: list[float] = []
    inj = FaultInjector(
        enabled=False,
        initial=FaultState(
            latency_ms=500, error_rate=1.0, dependency_latency_ms=500, dependency_error_rate=1.0
        ),
        sleep=slept.append,
    )
    assert inj.state == FaultState()
    inj.apply()  # would raise InjectedError and sleep if the fault were live
    assert slept == []
    assert inj.dependency_latency_s() == 0.0
    assert inj.dependency_should_fail() is False


def test_disabled_injector_refuses_reconfiguration() -> None:
    inj = FaultInjector(enabled=False)
    with pytest.raises(FaultsDisabledError):
        inj.configure({"error_rate": 1.0})
    with pytest.raises(FaultsDisabledError):
        inj.reset()
    assert inj.state == FaultState()


def test_enabled_injector_applies_latency_and_errors() -> None:
    slept: list[float] = []
    inj = FaultInjector(enabled=True, seed=1, sleep=slept.append)
    inj.configure({"latency_ms": 250, "error_rate": 1.0})
    with pytest.raises(InjectedError):
        inj.apply()
    assert slept == [0.25]
    inj.reset()
    inj.apply()
    assert inj.state == FaultState()


def test_error_sequence_is_reproducible_with_a_seed() -> None:
    def sequence(seed: int) -> list[bool]:
        inj = FaultInjector(enabled=True, seed=seed)
        inj.configure({"dependency_error_rate": 0.5})
        return [inj.dependency_should_fail() for _ in range(32)]

    assert sequence(42) == sequence(42)
    assert sequence(42) != sequence(43)


@pytest.mark.parametrize(
    "bad",
    [
        {"nope": 1},
        {"error_rate": 1.5},
        {"error_rate": -0.1},
        {"latency_ms": "100"},
        {"latency_ms": True},
        {"latency_ms": 60_000},
    ],
)
def test_validate_rejects_bad_input(bad: dict) -> None:
    with pytest.raises(ValueError, match=r"fault|number|within"):
        validate(bad)


# ---- over HTTP ---------------------------------------------------------------------------------


def test_control_endpoint_does_not_exist_when_disabled(make_server) -> None:
    # Even with FAULT_* env vars present, the switch is off: no endpoint, no effect.
    _, client = make_server(FAULT_ERROR_RATE="1", FAULT_LATENCY_MS="5000")
    for method in ("GET", "POST", "PUT", "DELETE"):
        status, _, _ = client.request(method, "/_faults", {"error_rate": 1.0})
        assert status == 404
    status, body = client.json("POST", "/checkout", VALID_ORDER)
    assert (status, body["status"]) == (200, "confirmed")


def test_control_endpoint_roundtrip_when_enabled(make_server) -> None:
    _, client = make_server(FAULT_INJECTION="1")
    assert client.json("GET", "/_faults")[1]["error_rate"] == 0.0
    assert client.json("POST", "/_faults", {"error_rate": 1.0})[0] == 200
    status, body = client.json("POST", "/checkout", VALID_ORDER)
    assert (status, body["error"]) == (500, "injected_fault")
    assert client.json("DELETE", "/_faults")[1]["error_rate"] == 0.0
    assert client.json("POST", "/checkout", VALID_ORDER)[0] == 200


def test_control_endpoint_validates_input(make_server) -> None:
    _, client = make_server(FAULT_INJECTION="1")
    assert client.json("POST", "/_faults", {"error_rate": 7})[0] == 400
    assert client.json("POST", "/_faults", ["not", "an", "object"])[0] == 400
    assert (
        client.request("POST", "/_faults", raw=b"{", headers={"Content-Type": "application/json"})[
            0
        ]
        == 400
    )


def test_initial_env_faults_apply_only_when_enabled(make_server) -> None:
    _, client = make_server(FAULT_INJECTION="1", FAULT_ERROR_RATE="1")
    assert client.json("POST", "/checkout", VALID_ORDER)[0] == 500
