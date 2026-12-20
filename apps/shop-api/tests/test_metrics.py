"""Metrics registry: exposition-format correctness and invariants."""

from __future__ import annotations

import re

import pytest

from shop_api.metrics import CONTENT_TYPE, DEFAULT_BUCKETS, Counter, Gauge, Histogram, Registry

# One exposition line: name{labels} value. Strict enough to catch malformed output.
_NAME = r"[a-zA-Z_:][a-zA-Z0-9_:]*"
_LABEL = r'[a-zA-Z_][a-zA-Z0-9_]*="(?:[^"\\\n]|\\.)*"'
_VALUE = r"(?:-?\d+(?:\.\d+)?(?:e[+-]?\d+)?|\+Inf)"
SAMPLE = re.compile(rf"^{_NAME}(?:\{{{_LABEL}(?:,{_LABEL})*\}})? {_VALUE}$")


def assert_valid_exposition(text: str) -> None:
    assert text.endswith("\n")
    for line in text.splitlines():
        if line.startswith("# HELP ") or line.startswith("# TYPE "):
            continue
        assert SAMPLE.match(line), f"malformed sample line: {line!r}"


def test_content_type_is_prometheus_text_format() -> None:
    assert CONTENT_TYPE.startswith("text/plain; version=0.0.4")


def test_counter_and_help_type_lines() -> None:
    reg = Registry()
    c = reg.register(Counter("jobs_total", "Jobs.", ("kind",)))
    c.inc(("a",))
    c.inc(("a",), 2)
    c.inc(("b",))
    text = reg.render()
    assert "# HELP jobs_total Jobs.\n# TYPE jobs_total counter\n" in text
    assert 'jobs_total{kind="a"} 3\n' in text
    assert 'jobs_total{kind="b"} 1\n' in text
    assert_valid_exposition(text)


def test_counter_rejects_negative_increment() -> None:
    with pytest.raises(ValueError, match="only increase"):
        Counter("x_total", "x").inc(amount=-1)


def test_label_arity_is_enforced() -> None:
    c = Counter("x_total", "x", ("a", "b"))
    with pytest.raises(ValueError, match="expected labels"):
        c.inc(("only-one",))


@pytest.mark.parametrize(
    ("raw", "escaped"),
    [
        ('say "hi"', r"say \"hi\""),
        ("back\\slash", r"back\\slash"),
        ("line\nbreak", r"line\nbreak"),
    ],
)
def test_label_values_are_escaped(raw: str, escaped: str) -> None:
    c = Counter("x_total", "x", ("v",))
    c.inc((raw,))
    assert f'x_total{{v="{escaped}"}} 1' in c.render()
    assert_valid_exposition(c.render() + "\n")


def test_gauge_set_inc_dec_and_function() -> None:
    g = Gauge("g", "g", ("s",))
    g.set(5, ("x",))
    g.inc(("x",))
    g.dec(("x",), 2)
    assert g.value(("x",)) == 4
    fn = Gauge("fn", "fn")
    fn.set_function(lambda: 1.0)
    assert "fn 1\n" in fn.render() + "\n"
    with pytest.raises(ValueError, match="label-less"):
        g.set_function(lambda: 0.0)


def test_histogram_buckets_are_cumulative_and_consistent() -> None:
    h = Histogram("lat_seconds", "lat", ("path",), buckets=(0.1, 0.5, 1.0))
    for value in (0.05, 0.1, 0.3, 0.7, 5.0):
        h.observe(value, ("/x",))
    lines = h.render().splitlines()
    assert 'lat_seconds_bucket{path="/x",le="0.1"} 2' in lines  # boundary is inclusive (<=)
    assert 'lat_seconds_bucket{path="/x",le="0.5"} 3' in lines
    assert 'lat_seconds_bucket{path="/x",le="1.0"} 4' in lines
    assert 'lat_seconds_bucket{path="/x",le="+Inf"} 5' in lines
    assert 'lat_seconds_count{path="/x"} 5' in lines
    sum_line = next(x for x in lines if x.startswith("lat_seconds_sum"))
    assert float(sum_line.rsplit(" ", 1)[1]) == pytest.approx(6.15)
    assert_valid_exposition(h.render() + "\n")


def test_histogram_buckets_cover_the_latency_slo_boundary() -> None:
    # service.yaml's latency SLI reads le="0.5"; renaming it would silently break the SLO.
    assert 0.5 in DEFAULT_BUCKETS
    h = Histogram("d_seconds", "d", ("path",))
    h.observe(0.2, ("/x",))
    assert 'd_seconds_bucket{path="/x",le="0.5"} 1' in h.render()


@pytest.mark.parametrize(
    "buckets",
    [
        (),
        (1.0, 1.0),
    ],
)
def test_histogram_rejects_bad_buckets(buckets: tuple[float, ...]) -> None:
    with pytest.raises(ValueError, match="buckets"):
        Histogram("h", "h", buckets=buckets)


def test_histogram_reserves_le_label() -> None:
    with pytest.raises(ValueError, match="reserved"):
        Histogram("h", "h", ("le",))


def test_registry_rejects_duplicate_names() -> None:
    reg = Registry()
    reg.register(Counter("dup_total", "d"))
    with pytest.raises(ValueError, match="duplicate"):
        reg.register(Counter("dup_total", "d"))
