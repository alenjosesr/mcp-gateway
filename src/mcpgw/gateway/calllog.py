"""The call log: one JSON line per call on standard output, and batches into Postgres.

Why this exists: standard output is the full record (ADR section 17). Postgres
gets the same rows in batches, away from the call itself, for the Activity
page. If Postgres is away, up to 10,000 rows wait in memory; after that the
oldest are dropped from the Activity page, never from standard output.
Arguments and results are never logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, literal_column, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from mcpgw import latency, telemetry
from mcpgw.db.engine import Database
from mcpgw.db.models import ApiKey, CallLog, CallStats

log = logging.getLogger("mcpgw.call")
MAX_WAITING = 10_000
#: Column sizes in ``call_log``. An app chooses the tool name it sends, so every
#: field is cut to fit before it is logged or stored.
_LIMITS = {
    "app": 40,
    "server": 40,
    "tool": 200,
    "result": 30,
    "gateway_copy": 200,
    "person": 200,
    "detail": 2000,
}


@dataclass
class CallRecord:
    """Who called what, the result and the time. Never arguments or results."""

    ts: datetime
    id: uuid.UUID
    app: str | None
    server: str | None
    tool: str | None
    result: str
    detail: str | None
    duration_ms: float
    gateway_copy: str
    trace_id: str | None
    person: str | None = None


def person_label(person: str | None, mode: str) -> str | None:
    """How the log names a person: their ID, a hash, or nothing (``MCPGW_LOG_PEOPLE``)."""
    if person is None or mode == "none":
        return None
    if mode == "hash":
        return hashlib.sha256(person.encode()).hexdigest()[:16]
    return person


# Adds the new bucket counts to the stored ones, element by element. A row from
# before migration 0003 has NULL there, which counts as zeros.
_ADD_BUCKETS = literal_column(
    "ARRAY(SELECT coalesce(old, 0) + coalesce(new, 0) "
    "FROM unnest(call_stats.buckets, excluded.buckets) WITH ORDINALITY AS t(old, new, i) "
    "ORDER BY i)"
)


@dataclass
class _Minute:
    """One minute's totals for one (app, server, tool, result)."""

    count: int = 0
    total: float = 0.0
    peak: float = 0.0
    buckets: list[int] = field(default_factory=lambda: [0] * latency.SIZE)

    def add(self, duration_ms: float) -> None:
        self.count += 1
        self.total += duration_ms
        self.peak = max(self.peak, duration_ms)
        self.buckets[latency.bucket_of(duration_ms)] += 1


class CallLogWriter:
    """Writes call records to standard output at once and to Postgres every second."""

    def __init__(self, db: Database):
        self.db = db
        self.waiting: deque[CallRecord] = deque(maxlen=MAX_WAITING)
        self.dropped = 0
        self._used_keys: set[uuid.UUID] = set()
        self._task: asyncio.Task | None = None

    def write(
        self, record: CallRecord, *, exposed: str | None = None, upstream_s: float = 0.0
    ) -> None:
        """Record one call. Never blocks and never fails the call.

        Every call passes here, so the metrics are counted here too
        (``telemetry.call_done``). ``exposed`` is the tool's name in the
        snapshot, ``None`` for a name the caller made up; ``upstream_s`` is the
        time spent waiting for the server.
        """
        telemetry.call_done(record, exposed=exposed, upstream_s=upstream_s)
        for name, limit in _LIMITS.items():
            value = getattr(record, name)
            if isinstance(value, str) and len(value) > limit:
                setattr(record, name, value[: limit - 1] + "…")
        line = {k: v for k, v in asdict(record).items() if v is not None}
        line["ts"] = record.ts.isoformat()
        line["id"] = str(record.id)
        log.info("call", extra={"call": line})
        if len(self.waiting) == self.waiting.maxlen:
            self.dropped += 1
        self.waiting.append(record)

    def key_used(self, key_id: uuid.UUID, app_id: uuid.UUID) -> None:
        """Remember that a key was used, to update ``last_used_at`` in the next batch."""
        self._used_keys.add(key_id)
        del app_id

    def start(self) -> None:
        """Start the background flush loop."""
        self._task = asyncio.create_task(self._loop(), name="call-log-writer")

    async def stop(self) -> None:
        """Flush what is left, then stop."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        with contextlib.suppress(Exception):
            await self.flush()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                await self.flush()
            except Exception as error:
                log.debug("Call log flush failed, will retry: %s", error)

    async def flush(self) -> None:
        """Write waiting rows, per-minute counts and key usage in one transaction."""
        if not self.waiting and not self._used_keys:
            return
        batch = list(self.waiting)
        self.waiting.clear()
        keys = set(self._used_keys)
        self._used_keys -= keys
        try:
            await self._write(batch, keys)
        except DBAPIError as error:
            if error.connection_invalidated or isinstance(error, OperationalError | InterfaceError):
                self._put_back(batch, keys)
                raise
            # Postgres refused the data itself. Retrying the same batch would
            # fail forever, so store the rows one by one and drop the bad ones.
            await self._write_one_by_one(batch, keys)
        except BaseException:
            self._put_back(batch, keys)
            raise

    def _put_back(self, batch: list[CallRecord], keys: set[uuid.UUID]) -> None:
        """Put rows back in front of newer ones; the deque drops the oldest if full."""
        room = MAX_WAITING - len(self.waiting)
        self.waiting.extendleft(reversed(batch[-room:] if room > 0 else []))
        self._used_keys |= keys

    async def _write_one_by_one(self, batch: list[CallRecord], keys: set[uuid.UUID]) -> None:
        for i, record in enumerate(batch):
            try:
                await self._write([record], keys if i == 0 else set())
            except DBAPIError as error:
                if error.connection_invalidated or isinstance(
                    error, OperationalError | InterfaceError
                ):
                    self._put_back(batch[i:], keys if i == 0 else set())
                    raise
                self.dropped += 1
                log.warning("Dropped a call log row Postgres refused: %s", type(error.orig))

    async def _write(self, batch: list[CallRecord], keys: set[uuid.UUID]) -> None:
        now = datetime.now(UTC)
        async with self.db.session() as session, session.begin():
            if batch:
                await session.execute(insert(CallLog), [asdict(r) for r in batch])
                stats: dict[tuple, _Minute] = {}
                for r in batch:
                    minute = r.ts.replace(second=0, microsecond=0)
                    k = (minute, r.app or "", r.server or "", r.tool or "", r.result)
                    stats.setdefault(k, _Minute()).add(r.duration_ms)
                for (minute, app, server, tool, result), m in stats.items():
                    stmt = insert(CallStats).values(
                        minute=minute,
                        app=app,
                        server=server,
                        tool=tool,
                        result=result,
                        count=m.count,
                        total_ms=m.total,
                        max_ms=m.peak,
                        buckets=m.buckets,
                    )
                    await session.execute(
                        stmt.on_conflict_do_update(
                            index_elements=["minute", "app", "server", "tool", "result"],
                            set_={
                                "count": CallStats.count + m.count,
                                "total_ms": CallStats.total_ms + m.total,
                                "max_ms": func.greatest(CallStats.max_ms, m.peak),
                                "buckets": _ADD_BUCKETS,
                            },
                        )
                    )
            if keys:
                await session.execute(
                    update(ApiKey).where(ApiKey.id.in_(keys)).values(last_used_at=now)
                )
