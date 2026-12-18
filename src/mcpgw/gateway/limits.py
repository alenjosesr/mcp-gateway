"""Limits per gateway copy: call rate per app, calls in progress per server copy, and skips.

Why this exists: one slow server copy must not use up everything, and one busy
app must not crowd out the others (ADR section 6). Limits count per gateway
copy on purpose: an exact shared limit would put the database in every call
(section 26). The gateway also learns from real calls: it skips a copy for 30
seconds after a failed connection or three timeouts in a row, but never the
last remaining copy (section 13).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

SKIP_FOR_S = 30.0
TIMEOUTS_BEFORE_SKIP = 3


class LimitReached(Exception):
    """A limit refused the call. ``retry_after`` is a hint for the app, in seconds."""

    def __init__(self, retry_after: float):
        super().__init__(f"retry after {retry_after:.0f}s")
        self.retry_after = retry_after


@dataclass
class _Bucket:
    tokens: float
    updated: float = field(default_factory=time.monotonic)


class Limits:
    """All limit state of one gateway copy, in memory."""

    def __init__(self) -> None:
        self._buckets: dict[uuid.UUID, _Bucket] = {}
        self._in_flight: dict[uuid.UUID, int] = {}
        self._skip_until: dict[uuid.UUID, float] = {}
        self._timeouts: dict[uuid.UUID, int] = {}

    def take(self, app_id: uuid.UUID, per_minute: int) -> None:
        """Spend one call from the app's bucket, or raise ``LimitReached``."""
        now = time.monotonic()
        rate = per_minute / 60.0
        bucket = self._buckets.setdefault(app_id, _Bucket(tokens=float(per_minute)))
        # A new bucket is made after ``now`` was read, so the time since can be a
        # hair below zero; without the clamp an app allowed 1 call a minute had
        # its first call refused.
        elapsed = max(0.0, now - bucket.updated)
        bucket.tokens = min(float(per_minute), bucket.tokens + elapsed * rate)
        bucket.updated = now
        if bucket.tokens < 1.0:
            raise LimitReached(max(1.0, (1.0 - bucket.tokens) / rate))
        bucket.tokens -= 1.0

    @contextlib.asynccontextmanager
    async def slot(self, copy_id: uuid.UUID, maximum: int) -> AsyncIterator[None]:
        """Hold one of the copy's ``maximum`` places for calls in progress."""
        if self._in_flight.get(copy_id, 0) >= maximum:
            raise LimitReached(5)
        self._in_flight[copy_id] = self._in_flight.get(copy_id, 0) + 1
        try:
            yield
        finally:
            self._in_flight[copy_id] -= 1

    def in_flight(self) -> int:
        """Calls in progress on this gateway copy, for the Overview page."""
        return sum(self._in_flight.values())

    def order(self, copies: Sequence[uuid.UUID]) -> list[uuid.UUID]:
        """Copies to try, least busy first; skipped ones only if nothing else is left."""
        now = time.monotonic()
        ready = [c for c in copies if self._skip_until.get(c, 0) <= now]
        skipped = [c for c in copies if c not in ready]
        ready.sort(key=lambda c: self._in_flight.get(c, 0))
        return ready + skipped

    def connection_failed(self, copy_id: uuid.UUID) -> None:
        """Skip this copy for 30 seconds."""
        self._skip_until[copy_id] = time.monotonic() + SKIP_FOR_S

    def timed_out(self, copy_id: uuid.UUID) -> None:
        """Count a timeout; three in a row skip the copy."""
        self._timeouts[copy_id] = self._timeouts.get(copy_id, 0) + 1
        if self._timeouts[copy_id] >= TIMEOUTS_BEFORE_SKIP:
            self._timeouts[copy_id] = 0
            self.connection_failed(copy_id)

    def succeeded(self, copy_id: uuid.UUID) -> None:
        """A good answer clears the timeout count."""
        self._timeouts.pop(copy_id, None)


async def sleep_jitter() -> None:
    """A tiny pause before a retry, so a burst of retries doesn't arrive at once."""
    await asyncio.sleep(0.05)
