"""Database connections with the time limits the ADR asks for.

Why this exists: section 4 says every request has a 5-second limit, waiting for
a token lock has 15 seconds, and connections only accept a primary that can
write. Without these limits a database failover can leave a connection hanging
forever, or keep reading old data from the former primary.

There are two pools. Token renewals hold a row lock while they wait for the
token service, so they get their own small pool (section 9) and can never use
up the connections that calls and the UI need.

TLS options in ``MCPGW_DATABASE_URL`` (``?sslmode=verify-full&sslrootcert=...``)
reach asyncpg as a connection string of their own, ``dsn``, because SQLAlchemy
would pass them on as keyword arguments asyncpg doesn't take
(``settings.split_tls_options``). The ``LISTEN`` connection reads them from the
address itself, so both kinds of connection use the same TLS settings.

Postgres enforces the limits itself and answers with an error. The driver's own
``command_timeout`` is only the last resort, one second later: it fires when
the server says nothing at all, which is what an outage looks like. If it fired
first, a copy waiting for another copy's token renewal would look like
"Postgres is down" and renew without the lock.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from mcpgw.settings import Settings

REQUEST_TIMEOUT_MS = 5_000
LOCK_TIMEOUT_MS = 15_000


def _engine(
    url: str,
    *,
    tls_dsn: str | None,
    pool_size: int,
    lock_timeout_ms: int,
    statement_timeout_ms: int,
) -> AsyncEngine:
    server_settings = {
        "application_name": "mcpgw",
        "statement_timeout": str(statement_timeout_ms),
        "lock_timeout": str(lock_timeout_ms),
        "idle_in_transaction_session_timeout": "60000",
    }
    connect_args = {
        "timeout": REQUEST_TIMEOUT_MS / 1000,
        "command_timeout": statement_timeout_ms / 1000 + 1,
        "server_settings": server_settings,
        # Only a primary that accepts writes: after a failover we must not keep
        # reading from the old one.
        "target_session_attrs": "read-write",
    }
    if tls_dsn:
        # The host, user and database SQLAlchemy passes win over this host-less one.
        connect_args["dsn"] = tls_dsn
    return create_async_engine(
        url,
        pool_size=pool_size,
        max_overflow=pool_size,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_timeout=REQUEST_TIMEOUT_MS / 1000,
        connect_args=connect_args,
    )


@dataclass
class Database:
    """The connection pools of one process."""

    engine: AsyncEngine
    renewal_engine: AsyncEngine
    session: async_sessionmaker
    renewal_session: async_sessionmaker

    @classmethod
    def connect(cls, settings: Settings) -> Database:
        """Create the pools. Nothing connects until the first use."""
        engine = _engine(
            settings.sqlalchemy_url,
            tls_dsn=settings.database_tls_dsn,
            pool_size=10,
            lock_timeout_ms=REQUEST_TIMEOUT_MS,
            statement_timeout_ms=REQUEST_TIMEOUT_MS,
        )
        # The lock wait must end with Postgres's "lock not available" (which the
        # renewal reports as waiting too long), so the statement limit is longer.
        renewal = _engine(
            settings.sqlalchemy_url,
            tls_dsn=settings.database_tls_dsn,
            pool_size=5,
            lock_timeout_ms=LOCK_TIMEOUT_MS,
            statement_timeout_ms=LOCK_TIMEOUT_MS + 1_000,
        )
        return cls(
            engine=engine,
            renewal_engine=renewal,
            session=async_sessionmaker(engine, expire_on_commit=False),
            renewal_session=async_sessionmaker(renewal, expire_on_commit=False),
        )

    async def close(self) -> None:
        """Close both pools."""
        await self.engine.dispose()
        await self.renewal_engine.dispose()
