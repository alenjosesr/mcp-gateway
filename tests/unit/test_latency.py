"""Percentiles from duration buckets (mcpgw.latency)."""

from __future__ import annotations

import random

import pytest

from mcpgw import latency


def _exact(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def test_bucket_edges():
    assert latency.bucket_of(0) == 0
    assert latency.bucket_of(1) == 0  # a value on a bound goes in that bound's bucket
    assert latency.bucket_of(1.01) == 1
    assert latency.bucket_of(60_000) == len(latency.BOUNDS_MS) - 1
    assert latency.bucket_of(10**9) == len(latency.BOUNDS_MS)  # the open last bucket


def test_no_calls_has_no_percentile():
    assert latency.percentile([0] * latency.SIZE, 0.95) is None


@pytest.mark.parametrize(
    "draw",
    [
        lambda r: r.uniform(2, 40),  # fast local calls
        lambda r: r.lognormvariate(4, 1),  # long tail around 55 ms
        lambda r: r.expovariate(1 / 800),  # slow servers
        lambda r: 12 if r.random() < 0.97 else r.uniform(2_000, 9_000),  # rare slow calls
    ],
)
def test_estimate_is_close_to_the_exact_percentile(draw):
    r = random.Random(7)
    values = [draw(r) for _ in range(20_000)]
    estimate = latency.percentile(latency.counts_for(values), 0.95, max(values))
    exact = _exact(values, 0.95)
    assert estimate == pytest.approx(exact, rel=0.3)


def test_estimate_never_exceeds_the_slowest_call():
    counts = latency.counts_for([8.0] * 100)
    assert latency.percentile(counts, 0.95, max_ms=8.0) <= 8.0


def test_slower_than_every_bound_uses_the_slowest_call():
    counts = latency.counts_for([90_000.0] * 10)
    assert latency.percentile(counts, 0.95, max_ms=90_000.0) == pytest.approx(90_000, rel=0.05)
