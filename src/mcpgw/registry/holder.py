"""Keeps the current snapshot fresh: Postgres ``LISTEN``, plus a reload every 10 seconds.

Why this exists: a rule change must reach every gateway copy within a second
(ADR section 4), and a lost notice must not leave a copy behind for long. If
the database is away, the old snapshot stays in use until ``MCPGW_MAX_STALE``;
after that calls are refused, never let through unchecked.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable

import asyncpg
from sqlalchemy import text

from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.logs import alert
from mcpgw.registry.changes import CHANNEL
from mcpgw.registry.snapshot import Snapshot, load
from mcpgw.settings import Settings

log = logging.getLogger("mcpgw.holder")
Listener = Callable[[Snapshot, Snapshot | None], Awaitable[None]]


class SnapshotHolder:
    """Owns the current snapshot of one process and swaps in new ones."""

    def __init__(self, settings: Settings, db: Database, vault: Vault):
        self.settings = settings
        self.db = db
        self.vault = vault
        self.current: Snapshot | None = None
        self.loaded_monotonic: float = 0.0
        self.version = 0
        self._listeners: list[Listener] = []
        self._wake = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._stale_alerted = False

    def on_change(self, listener: Listener) -> None:
        """Call ``listener(new, old)`` after every successful reload."""
        self._listeners.append(listener)

    @property
    def age_s(self) -> float:
        """Seconds since the last successful reload."""
        return time.monotonic() - self.loaded_monotonic if self.current else float("inf")

    def is_stale(self) -> bool:
        """True when the snapshot is older than ``MCPGW_MAX_STALE`` and calls must be refused."""
        return self.age_s > self.settings.max_stale.total_seconds()

    async def reload(self) -> Snapshot:
        """Load a new snapshot in one consistent read and tell the listeners."""
        async with self.db.engine.connect() as conn:
            conn = await conn.execution_options(isolation_level="REPEATABLE READ")
            async with conn.begin():
                await conn.execute(text("SET TRANSACTION READ ONLY"))
                snapshot = await load(conn, self.vault)
        old, self.current = self.current, snapshot
        self.loaded_monotonic = time.monotonic()
        self.version += 1
        self._stale_alerted = False
        for listener in self._listeners:
            try:
                await listener(snapshot, old)
            except Exception:
                log.exception("A snapshot listener failed")
        return snapshot

    async def start(self) -> None:
        """Load the first snapshot (retrying until the database answers) and start the loops."""
        delay = 0.5
        while True:
            try:
                await self.reload()
                break
            except (OSError, asyncpg.PostgresError, Exception) as error:
                log.warning("Can't load the first snapshot yet: %s", error)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 5)
        self._tasks = [
            asyncio.create_task(self._listen_loop(), name="snapshot-listen"),
            asyncio.create_task(self._reload_loop(), name="snapshot-reload"),
        ]

    async def stop(self) -> None:
        """Stop the background loops."""
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _reload_loop(self) -> None:
        interval = self.settings.reload_interval.total_seconds()
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=interval)
            self._wake.clear()
            await asyncio.sleep(0.05)  # gather a burst of notices into one reload
            self._wake.clear()
            try:
                await self.reload()
            except Exception as error:
                log.warning("Snapshot reload failed, keeping the old one: %s", error)
                if self.is_stale() and not self._stale_alerted:
                    self._stale_alerted = True
                    alert(
                        "stale_snapshot",
                        "No database for too long: calls are refused until it is back",
                        max_stale=str(self.settings.max_stale),
                    )

    async def _listen_loop(self) -> None:
        """Hold one direct connection with ``LISTEN``. A pooler in transaction mode breaks this."""
        while True:
            conn = None
            try:
                conn = await asyncpg.connect(self.settings.asyncpg_url, timeout=5)
                await conn.add_listener(CHANNEL, lambda *_: self._wake.set())
                self._wake.set()  # we may have missed notices while disconnected
                while not conn.is_closed():
                    await asyncio.sleep(5)
                    await conn.execute("SELECT 1", timeout=5)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.info("Change listener disconnected (%s), retrying", error)
            finally:
                if conn is not None and not conn.is_closed():
                    with contextlib.suppress(Exception):
                        await conn.close(timeout=2)
            await asyncio.sleep(2)
