"""Call durations counted in fixed buckets, so percentiles come from small sums.

The per-minute stats keep one count per bucket. A percentile over any window
then adds up a few dozen numbers per row, instead of sorting every call in the
raw call log, which at the ADR's rates is tens of millions of rows a week.

The bounds grow by about 1.5 each step, so an estimate is never off by more
than about a quarter of the true value, which is plenty for "slowest 5%".
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence

# Upper bound of each bucket in milliseconds; one more bucket holds everything slower.
BOUNDS_MS: tuple[float, ...] = (
    1, 2, 3, 5, 7, 10, 15, 20, 30, 50, 75, 100, 150, 200, 300, 500, 750,
    1_000, 1_500, 2_000, 3_000, 5_000, 7_500, 10_000, 15_000, 20_000, 30_000, 60_000,
)  # fmt: skip
SIZE = len(BOUNDS_MS) + 1


def bucket_of(duration_ms: float) -> int:
    """Index of the bucket a duration falls in. A value on a bound goes in that bound's bucket."""
    return bisect.bisect_left(BOUNDS_MS, duration_ms)


def counts_for(durations_ms: Sequence[float]) -> list[int]:
    """Bucket counts for some durations."""
    counts = [0] * SIZE
    for d in durations_ms:
        counts[bucket_of(d)] += 1
    return counts


def percentile(counts: Sequence[int], q: float, max_ms: float | None = None) -> float | None:
    """Estimate the ``q`` percentile (0 < q < 1) from bucket counts.

    Interpolates inside the bucket where the percentile falls. The last bucket
    has no upper bound, so the slowest call seen (``max_ms``) closes it. The
    estimate is never above ``max_ms``. ``None`` when there are no calls.
    """
    total = sum(counts)
    if total == 0:
        return None
    rank = q * total
    seen = 0
    for i, n in enumerate(counts):
        if n and seen + n >= rank:
            low = BOUNDS_MS[i - 1] if i > 0 else 0.0
            high = BOUNDS_MS[i] if i < len(BOUNDS_MS) else max(max_ms or low, low)
            value = low + (high - low) * (rank - seen) / n
            return min(value, max_ms) if max_ms is not None else value
        seen += n
    return max_ms  # unreachable with consistent counts
