"""Housekeeping: daily call-log partitions, retention, and our own copies' heartbeat.

Why this exists: ``control`` creates the call log's daily partitions a week
ahead and drops the ones older than ``MCPGW_LOG_DAYS`` (ADR section 17). Every
copy writes a heartbeat to ``gateway_copy`` so the Overview page can show "3
copies, all up to date".
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import delete, text
from sqlalchemy.dialects.postgresql import insert

from mcpgw import __version__
from mcpgw.db.engine import Database
from mcpgw.db.models import CallStats, ChangeLog, GatewayCopy, UiSession
from mcpgw.registry.holder import SnapshotHolder

log = logging.getLogger("mcpgw.maintenance")
AHEAD_DAYS = 7
#: Advisory lock id for creating partitions ("mcpgwprt" in hex, any constant would do).
PARTITION_LOCK = 0x6D63706777707274
#: A housekeeping failure that repeats is logged again after this long.
REPEAT_WARNING_S = 600.0


def partition_name(day: date) -> str:
    """``call_log_20261218``."""
    return f"call_log_{day:%Y%m%d}"


async def ensure_partitions(db: Database, today: date | None = None) -> int:
    """Create the partitions for today and the next week, if missing; return how many failed.

    One transaction per day, and a failed day is logged and skipped: after a
    long outage a day's rows may already sit in ``call_log_default``, and
    Postgres then refuses that day's partition. That must not stop the other
    days, nor (in the lifespan) the control copy itself. A transaction-level
    advisory lock keeps two control copies that start together from racing
    on the same ``CREATE TABLE``.
    """
    today = today or datetime.now(UTC).date()
    failed = 0
    for offset in range(AHEAD_DAYS + 1):
        day = today + timedelta(days=offset)
        try:
            async with db.engine.begin() as conn:
                await conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PARTITION_LOCK})
                await conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {partition_name(day)} PARTITION OF call_log "
                        f"FOR VALUES FROM ('{day.isoformat()}') TO "
                        f"('{(day + timedelta(days=1)).isoformat()}')"
                    )
                )
        except Exception as error:
            failed += 1
            log.warning("Can't create the call-log partition for %s: %s", day, error)
    if failed:
        log.warning(
            "%d of %d call-log partitions are missing; those days' calls go to "
            "call_log_default. Housekeeping tries again every hour.",
            failed,
            AHEAD_DAYS + 1,
        )
    return failed


async def drop_old(db: Database, keep_days: int, today: date | None = None) -> None:
    """Drop call-log partitions and stats older than ``keep_days``; end expired UI sessions."""
    today = today or datetime.now(UTC).date()
    cutoff = today - timedelta(days=keep_days)
    async with db.engine.begin() as conn:
        rows = await conn.execute(
            text(
                "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'call_log'"
            )
        )
        for (name,) in rows.all():
            if name.startswith("call_log_2") and name[9:] < f"{cutoff:%Y%m%d}":
                await conn.execute(text(f"DROP TABLE IF EXISTS {name}"))
        since = datetime.combine(cutoff, datetime.min.time(), UTC)
        await conn.execute(text("DELETE FROM call_log_default WHERE ts < :c"), {"c": since})
        await conn.execute(delete(CallStats).where(CallStats.minute < since))
        await conn.execute(delete(ChangeLog).where(ChangeLog.ts < since - timedelta(days=358)))
        await conn.execute(delete(UiSession).where(UiSession.expires_at < datetime.now(UTC)))


async def heartbeat(db: Database, copy_id: str, role: str, holder: SnapshotHolder | None) -> None:
    """Note that this copy is alive and how fresh its snapshot is."""
    now = datetime.now(UTC)
    loaded = now - timedelta(seconds=holder.age_s) if holder and holder.current else None
    values = {
        "id": copy_id,
        "role": role,
        "version": __version__,
        "last_seen_at": now,
        "snapshot_loaded_at": loaded,
        "snapshot_version": holder.version if holder else None,
    }
    stmt = insert(GatewayCopy).values(**values)
    async with db.session() as session, session.begin():
        await session.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=values))


class Housekeeper:
    """Runs heartbeats on every copy, and partition upkeep on control copies."""

    def __init__(
        self,
        db: Database,
        copy_id: str,
        role: str,
        holder: SnapshotHolder | None,
        *,
        control: bool,
        log_days: int,
    ):
        self.db, self.copy_id, self.role, self.holder = db, copy_id, role, holder
        self.control, self.log_days = control, log_days
        self._task: asyncio.Task | None = None
        self._last_warning: tuple[str, float] | None = None

    def start(self) -> None:
        """Start the loop."""
        self._task = asyncio.create_task(self._loop(), name="housekeeping")

    async def stop(self) -> None:
        """Stop the loop."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        last_partitions = 0.0
        loop = asyncio.get_running_loop()
        while True:
            try:
                await heartbeat(self.db, self.copy_id, self.role, self.holder)
                if self.control and loop.time() - last_partitions > 3600:
                    await ensure_partitions(self.db)
                    await drop_old(self.db, self.log_days)
                    last_partitions = loop.time()
                self._last_warning = None
            except Exception as error:
                self._warn(f"Housekeeping failed: {error}", loop.time())
            await asyncio.sleep(15)

    def _warn(self, message: str, now: float) -> None:
        """Log a failure at warning; the same one again only after 10 minutes (runs every 15 s)."""
        last = self._last_warning
        if last is None or last[0] != message or now - last[1] >= REPEAT_WARNING_S:
            log.warning("%s", message)
            self._last_warning = (message, now)
        else:
            log.debug("%s", message)
