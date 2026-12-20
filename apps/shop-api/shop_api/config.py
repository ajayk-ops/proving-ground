"""Environment-driven configuration with strict validation.

Bad config must fail at startup with a clear message, not at 3am as a half-working pod.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from shop_api import __version__
from shop_api.faults import FaultState

SERVICE_NAME = "shop-api"


class ConfigError(ValueError):
    """Raised when an environment variable is present but unusable."""


def _get(env: Mapping[str, str], key: str, default: str) -> str:
    value = env.get(key)
    return default if value is None or value == "" else value


def _number(
    env: Mapping[str, str], key: str, default: float, *, lo: float, hi: float, integer: bool = False
) -> float:
    raw = _get(env, key, str(default))
    try:
        value = int(raw) if integer else float(raw)
    except ValueError as exc:
        raise ConfigError(
            f"{key}={raw!r} is not a valid {'integer' if integer else 'number'}"
        ) from exc
    if not lo <= value <= hi:
        raise ConfigError(f"{key}={raw!r} out of range [{lo}, {hi}]")
    return value


@dataclass(frozen=True)
class Config:
    """Immutable runtime configuration."""

    host: str
    port: int
    version: str
    commit: str
    log_level: str
    fault_injection: bool
    orders_db_url: str | None
    dependency_timeout_s: float
    retry_attempts: int
    retry_base_s: float
    retry_cap_s: float
    request_deadline_s: float
    breaker_failure_threshold: int
    breaker_recovery_s: float
    work_ms: float
    max_body_bytes: int
    shutdown_drain_s: float
    shutdown_timeout_s: float
    fault_seed: int | None
    fault_initial: FaultState

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        """Build a Config from ``env`` (defaults to ``os.environ``)."""
        e = os.environ if env is None else env
        level = _get(e, "LOG_LEVEL", "INFO").upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ConfigError(f"LOG_LEVEL={level!r} must be DEBUG, INFO, WARNING or ERROR")
        url = _get(e, "ORDERS_DB_URL", "")
        if url and not url.startswith("http://"):
            # The in-cluster stub speaks plain HTTP behind a NetworkPolicy; refusing other
            # schemes keeps this client from becoming a generic SSRF primitive.
            raise ConfigError("ORDERS_DB_URL must start with http://")
        seed = int(_number(e, "FAULT_SEED", -1, lo=-1, hi=2**31, integer=True))
        return cls(
            # 0.0.0.0 is required inside a container; the Pod's NetworkPolicy is the boundary.
            host=_get(e, "HOST", "0.0.0.0"),  # noqa: S104
            port=int(_number(e, "PORT", 8080, lo=0, hi=65535, integer=True)),
            version=_get(e, "BUILD_VERSION", __version__),
            commit=_get(e, "BUILD_COMMIT", "unknown"),
            log_level=level,
            fault_injection=_get(e, "FAULT_INJECTION", "0") == "1",
            orders_db_url=url or None,
            dependency_timeout_s=_number(e, "DEPENDENCY_TIMEOUT_MS", 300, lo=10, hi=10_000) / 1000,
            retry_attempts=int(_number(e, "RETRY_ATTEMPTS", 3, lo=1, hi=5, integer=True)),
            retry_base_s=_number(e, "RETRY_BASE_MS", 25, lo=1, hi=1000) / 1000,
            retry_cap_s=_number(e, "RETRY_CAP_MS", 200, lo=1, hi=5000) / 1000,
            request_deadline_s=_number(e, "REQUEST_DEADLINE_MS", 1500, lo=50, hi=30_000) / 1000,
            breaker_failure_threshold=int(
                _number(e, "BREAKER_FAILURE_THRESHOLD", 5, lo=1, hi=100, integer=True)
            ),
            breaker_recovery_s=_number(e, "BREAKER_RECOVERY_MS", 5000, lo=100, hi=300_000) / 1000,
            work_ms=_number(e, "CHECKOUT_WORK_MS", 10, lo=0, hi=5000),
            max_body_bytes=int(
                _number(e, "MAX_BODY_BYTES", 16_384, lo=64, hi=1_048_576, integer=True)
            ),
            shutdown_drain_s=_number(e, "SHUTDOWN_DRAIN_SECONDS", 5, lo=0, hi=120),
            shutdown_timeout_s=_number(e, "SHUTDOWN_TIMEOUT_SECONDS", 20, lo=1, hi=600),
            fault_seed=None if seed < 0 else seed,
            # Parsed even when injection is off so typos fail fast; the injector then ignores them.
            fault_initial=FaultState(
                latency_ms=_number(e, "FAULT_LATENCY_MS", 0, lo=0, hi=30_000),
                error_rate=_number(e, "FAULT_ERROR_RATE", 0, lo=0, hi=1),
                dependency_latency_ms=_number(e, "FAULT_DEPENDENCY_LATENCY_MS", 0, lo=0, hi=30_000),
                dependency_error_rate=_number(e, "FAULT_DEPENDENCY_ERROR_RATE", 0, lo=0, hi=1),
            ),
        )
