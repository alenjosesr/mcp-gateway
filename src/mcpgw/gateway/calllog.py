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
import contextvars
import hmac
import logging
import time
import uuid
from collections import deque
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from sqlalchemy import delete, func, literal_column, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from mcpgw import latency, telemetry
from mcpgw.db.engine import Database
from mcpgw.db.models import ApiKey, AppClient, CallLog, CallStats

log = logging.getLogger("mcpgw.call")
MAX_WAITING = 10_000
#: Clients of company tokens remembered between two flushes, per copy.
MAX_CLIENTS_WAITING = 100
#: Refused clients the database keeps for the Apps page; the oldest go first.
MAX_UNKNOWN_CLIENTS = 100
#: A refused client is logged at most once per this long, per copy.
UNKNOWN_LOG_S = 600.0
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
    "via": 20,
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
    #: ``try_it`` when an admin ran the tool from the console; then ``person`` is the admin.
    via: str | None = None


def person_label(person: str | None, mode: str, key: bytes = b"") -> str | None:
    """How the log names a person: their ID, a hash, or nothing (``MCPGW_LOG_PEOPLE``).

    The hash is keyed (HMAC-SHA256 with a key derived from the encryption
    key), so the same person gets the same label on every copy and the
    Activity page can still group their calls, but a label can't be turned
    back into an ID by hashing a list of email addresses, which a plain hash
    allows (Okta's ``sub`` is often the login name).
    """
    if person is None or mode == "none":
        return None
    if mode == "hash":
        return hmac.new(key, person.encode(), "sha256").hexdigest()[:24]
    return person


#: Records written in this context, for ``observed``.
_OBSERVED: contextvars.ContextVar[list[CallRecord] | None] = contextvars.ContextVar(
    "mcpgw_observed_calls", default=None
)


@contextlib.contextmanager
def observed() -> Iterator[list[CallRecord]]:
    """Collect the call records written in this context and the tasks started from it.

    Try it runs a tool through the in-process MCP client and needs the result
    the call path decided (``ok``, ``not_allowed``, ``timeout``...) without
    reading it back from Postgres.
    """
    seen: list[CallRecord] = []
    token = _OBSERVED.set(seen)
    try:
        yield seen
    finally:
        _OBSERVED.reset(token)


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

    def __init__(self, db: Database, *, people: str = "hash", people_key: bytes = b""):
        self.db = db
        self.people = people
        self._people_key = people_key
        self.waiting: deque[CallRecord] = deque(maxlen=MAX_WAITING)
        self.dropped = 0
        self._used_keys: set[uuid.UUID] = set()
        self._clients: set[tuple[str, str]] = set()
        self._warned: dict[tuple[str, str], float] = {}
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
        record.person = person_label(record.person, self.people, self._people_key)
        for name, limit in _LIMITS.items():
            value = getattr(record, name)
            if isinstance(value, str) and len(value) > limit:
                setattr(record, name, value[: limit - 1] + "…")
        line = {k: v for k, v in asdict(record).items() if v is not None}
        line["ts"] = record.ts.isoformat()
        line["id"] = str(record.id)
        log.info("call", extra={"call": line})
        if (seen := _OBSERVED.get()) is not None:
            seen.append(record)
        if len(self.waiting) == self.waiting.maxlen:
            self.dropped += 1
        self.waiting.append(record)

    def key_used(self, key_id: uuid.UUID, app_id: uuid.UUID) -> None:
        """Remember that a key was used, to update ``last_used_at`` in the next batch."""
        self._used_keys.add(key_id)
        del app_id

    def client_seen(self, issuer: str, client_id: str, *, known: bool) -> None:
        """Remember a company token's client, to note when it was last seen.

        A client no app has yet is stored without an app, so the Apps page can
        offer to add it. Only clients of fully checked tokens get here, so a
        stranger can't fill the list. It is bounded anyway: at most
        ``MAX_CLIENTS_WAITING`` per flush per copy, and the database keeps the
        newest ``MAX_UNKNOWN_CLIENTS`` refused ones.
        """
        pair = (issuer, client_id)
        if len(self._clients) < MAX_CLIENTS_WAITING:
            self._clients.add(pair)
        if known:
            return
        now = time.monotonic()
        if now - self._warned.get(pair, -UNKNOWN_LOG_S) >= UNKNOWN_LOG_S:
            if len(self._warned) >= 1000:
                self._warned = {p: t for p, t in self._warned.items() if now - t < UNKNOWN_LOG_S}
            if len(self._warned) < 1000:
                self._warned[pair] = now
                log.warning(
                    "Refused a company token: no app has its client ID",
                    extra={"issuer": issuer, "client_id": client_id},
                )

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
        if self._clients:
            clients, self._clients = self._clients, set()
            try:
                await self._write_clients(clients)
            except Exception:
                log.debug("Couldn't note company token clients; they are noted on next use")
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

    async def _write_clients(self, clients: set[tuple[str, str]]) -> None:
        """Note when each client was seen; keep only the newest refused ones."""
        now = datetime.now(UTC)
        async with self.db.session() as session, session.begin():
            stmt = insert(AppClient).values(
                [{"issuer": i, "client_id": c, "last_seen_at": now} for i, c in sorted(clients)]
            )
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["issuer", "client_id"],
                    set_={"last_seen_at": stmt.excluded.last_seen_at},
                )
            )
            newest = (
                select(AppClient.id)
                .where(AppClient.app_id.is_(None))
                .order_by(AppClient.last_seen_at.desc())
                .limit(MAX_UNKNOWN_CLIENTS)
            )
            await session.execute(
                delete(AppClient).where(AppClient.app_id.is_(None), AppClient.id.not_in(newest))
            )

    def _put_back(self, batch: list[CallRecord], keys: set[uuid.UUID]) -> None:
        """Put rows back in front of newer ones; the oldest that don't fit are dropped."""
        room = max(0, MAX_WAITING - len(self.waiting))
        self.dropped += max(0, len(batch) - room)  # counted, like any row that is dropped (#48)
        self.waiting.extendleft(reversed(batch[-room:] if room else []))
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
                    # A name the app made up isn't a stats row of its own, as in the
                    # metrics: random names would add rows without limit (#49).
                    tool = "" if r.result == "unknown_tool" else r.tool or ""
                    k = (minute, r.app or "", r.server or "", tool, r.result)
                    stats.setdefault(k, _Minute()).add(r.duration_ms)
                # In key order, so two copies lock the same rows in the same order
                # and can't deadlock each other (#41).
                for (minute, app, server, tool, result), m in sorted(stats.items()):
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
