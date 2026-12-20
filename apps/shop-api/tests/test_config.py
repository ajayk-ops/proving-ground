"""Config parsing: defaults are safe, bad values fail fast with a clear message."""

from __future__ import annotations

import pytest

from shop_api import __version__
from shop_api.config import Config, ConfigError
from shop_api.faults import FaultState


def test_defaults() -> None:
    cfg = Config.from_env({})
    assert cfg.port == 8080
    assert cfg.version == __version__
    assert cfg.fault_injection is False
    assert cfg.orders_db_url is None
    assert cfg.fault_initial == FaultState()
    assert cfg.fault_seed is None


@pytest.mark.parametrize("value", ["", "0", "true", "yes", "2"])
def test_fault_injection_requires_exactly_1(value: str) -> None:
    assert Config.from_env({"FAULT_INJECTION": value}).fault_injection is False
    assert Config.from_env({"FAULT_INJECTION": "1"}).fault_injection is True


@pytest.mark.parametrize(
    ("env", "needle"),
    [
        ({"PORT": "http"}, "PORT"),
        ({"PORT": "70000"}, "out of range"),
        ({"LOG_LEVEL": "TRACE"}, "LOG_LEVEL"),
        ({"ORDERS_DB_URL": "https://db.example.com"}, "http://"),
        ({"DEPENDENCY_TIMEOUT_MS": "0"}, "out of range"),
        ({"RETRY_ATTEMPTS": "99"}, "out of range"),
        ({"FAULT_ERROR_RATE": "2"}, "out of range"),
        ({"FAULT_SEED": "abc"}, "FAULT_SEED"),
    ],
)
def test_invalid_values_raise_config_error(env: dict[str, str], needle: str) -> None:
    with pytest.raises(ConfigError, match=needle):
        Config.from_env(env)


def test_milliseconds_are_converted_to_seconds() -> None:
    cfg = Config.from_env({"DEPENDENCY_TIMEOUT_MS": "250", "BREAKER_RECOVERY_MS": "2000"})
    assert cfg.dependency_timeout_s == pytest.approx(0.25)
    assert cfg.breaker_recovery_s == pytest.approx(2.0)
