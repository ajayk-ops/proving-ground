"""A minimal, thread-safe Prometheus metrics registry (text exposition format 0.0.4).

Hand-rolled on purpose: the service is stdlib-only, and the exposition format is small
enough that owning it is cheaper than a dependency. Only the features the service uses
are implemented (counter, gauge, histogram, fixed label sets).
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Iterable, Sequence
from typing import TypeVar

_M = TypeVar("_M", bound="_Metric")

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

# Includes 0.5 and 1.0 on purpose: the latency SLO in service.yaml is "99% faster than 500ms",
# which is evaluated from the le="0.5" bucket. Moving these boundaries breaks the SLI.
DEFAULT_BUCKETS: tuple[float, ...] = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _escape_help(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\n", "\\n")


def _fmt(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if float(value).is_integer() and abs(value) < 1e15:
        return str(int(value))
    return repr(float(value))


def _labels(
    names: Sequence[str], values: Sequence[str], extra: Iterable[tuple[str, str]] = ()
) -> str:
    pairs = [*zip(names, values, strict=True), *extra]
    if not pairs:
        return ""
    return "{" + ",".join(f'{k}="{_escape_label(v)}"' for k, v in pairs) + "}"


class _Metric:
    kind = "untyped"

    def __init__(self, name: str, documentation: str, labelnames: Sequence[str] = ()) -> None:
        self.name = name
        self.documentation = documentation
        self.labelnames = tuple(labelnames)
        self._lock = threading.Lock()

    def _key(self, labels: Sequence[str]) -> tuple[str, ...]:
        key = tuple(str(v) for v in labels)
        if len(key) != len(self.labelnames):
            raise ValueError(
                f"{self.name}: expected labels {self.labelnames}, got {len(key)} values"
            )
        return key

    def _samples(self) -> list[str]:
        raise NotImplementedError

    def render(self) -> str:
        head = [
            f"# HELP {self.name} {_escape_help(self.documentation)}",
            f"# TYPE {self.name} {self.kind}",
        ]
        return "\n".join([*head, *self._samples()])


class Counter(_Metric):
    """Monotonic counter."""

    kind = "counter"

    def __init__(self, name: str, documentation: str, labelnames: Sequence[str] = ()) -> None:
        super().__init__(name, documentation, labelnames)
        self._values: dict[tuple[str, ...], float] = {}

    def inc(self, labels: Sequence[str] = (), amount: float = 1.0) -> None:
        if amount < 0:
            raise ValueError("counters can only increase")
        key = self._key(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def value(self, labels: Sequence[str] = ()) -> float:
        with self._lock:
            return self._values.get(self._key(labels), 0.0)

    def _samples(self) -> list[str]:
        with self._lock:
            items = sorted(self._values.items())
        return [f"{self.name}{_labels(self.labelnames, k)} {_fmt(v)}" for k, v in items]


class Gauge(_Metric):
    """Value that can go up and down; optionally computed on scrape via ``set_function``."""

    kind = "gauge"

    def __init__(self, name: str, documentation: str, labelnames: Sequence[str] = ()) -> None:
        super().__init__(name, documentation, labelnames)
        self._values: dict[tuple[str, ...], float] = {}
        self._fn: Callable[[], float] | None = None

    def set(self, value: float, labels: Sequence[str] = ()) -> None:
        key = self._key(labels)
        with self._lock:
            self._values[key] = float(value)

    def inc(self, labels: Sequence[str] = (), amount: float = 1.0) -> None:
        key = self._key(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def dec(self, labels: Sequence[str] = (), amount: float = 1.0) -> None:
        self.inc(labels, -amount)

    def set_function(self, fn: Callable[[], float]) -> None:
        """Compute the (label-less) value at scrape time, so it can never go stale."""
        if self.labelnames:
            raise ValueError("set_function supports label-less gauges only")
        self._fn = fn

    def value(self, labels: Sequence[str] = ()) -> float:
        if self._fn is not None:
            return float(self._fn())
        with self._lock:
            return self._values.get(self._key(labels), 0.0)

    def _samples(self) -> list[str]:
        if self._fn is not None:
            return [f"{self.name} {_fmt(float(self._fn()))}"]
        with self._lock:
            items = sorted(self._values.items())
        return [f"{self.name}{_labels(self.labelnames, k)} {_fmt(v)}" for k, v in items]


class Histogram(_Metric):
    """Cumulative-bucket histogram (``_bucket``, ``_sum``, ``_count``)."""

    kind = "histogram"

    def __init__(
        self,
        name: str,
        documentation: str,
        labelnames: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_BUCKETS,
    ) -> None:
        super().__init__(name, documentation, labelnames)
        bounds = sorted(float(b) for b in buckets)
        if not bounds or bounds != sorted(set(bounds)):
            raise ValueError("buckets must be non-empty and strictly increasing")
        if "le" in self.labelnames:
            raise ValueError("'le' is reserved for histogram buckets")
        self.bounds = tuple(bounds)
        # per label set: [per-bucket (non-cumulative) counts..., +Inf count], sum
        self._counts: dict[tuple[str, ...], list[int]] = {}
        self._sums: dict[tuple[str, ...], float] = {}

    def observe(self, value: float, labels: Sequence[str] = ()) -> None:
        key = self._key(labels)
        with self._lock:
            counts = self._counts.setdefault(key, [0] * (len(self.bounds) + 1))
            for i, bound in enumerate(self.bounds):
                if value <= bound:
                    counts[i] += 1
                    break
            else:
                counts[-1] += 1
            self._sums[key] = self._sums.get(key, 0.0) + value

    def _samples(self) -> list[str]:
        with self._lock:
            snapshot = [(k, list(c), self._sums[k]) for k, c in sorted(self._counts.items())]
        lines: list[str] = []
        for key, counts, total in snapshot:
            running = 0
            for bound, n in zip(self.bounds, counts, strict=False):
                running += n
                labels = _labels(self.labelnames, key, [("le", repr(bound))])
                lines.append(f"{self.name}_bucket{labels} {running}")
            running += counts[-1]
            lines.append(
                f"{self.name}_bucket{_labels(self.labelnames, key, [('le', '+Inf')])} {running}"
            )
            lines.append(f"{self.name}_sum{_labels(self.labelnames, key)} {_fmt(total)}")
            lines.append(f"{self.name}_count{_labels(self.labelnames, key)} {running}")
        return lines


class Registry:
    """Holds metrics and renders them in a stable order."""

    def __init__(self) -> None:
        self._metrics: list[_Metric] = []
        self._names: set[str] = set()

    def register(self, metric: _M) -> _M:
        if metric.name in self._names:
            raise ValueError(f"duplicate metric {metric.name}")
        self._names.add(metric.name)
        self._metrics.append(metric)
        return metric

    def render(self) -> str:
        return "\n".join(m.render() for m in self._metrics) + "\n"
