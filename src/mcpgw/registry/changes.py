"""Record a settings change and tell every gateway copy, in the same transaction.

Why this exists: section 4 says a change and its Postgres ``NOTIFY`` commit
together. If the transaction rolls back, no copy is told; if it commits, every
listening copy reloads. The change log never stores secrets.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mcpgw.db.models import ChangeLog

CHANNEL = "mcpgw_changes"
_SECRET_KEYS = {
    "secret",
    "secrets",
    "password",
    "client_secret",
    "private_key",
    "client_key",
    "value",
    "token",
    "hash",
}


def scrub(value: Any) -> Any:
    """Drop secret fields from a before/after record."""
    if isinstance(value, dict):
        return {k: ("***" if k in _SECRET_KEYS else scrub(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    return value


async def notify(session: AsyncSession, what: str = "change") -> None:
    """Queue a ``NOTIFY``; Postgres sends it only when the transaction commits."""
    await session.execute(text("SELECT pg_notify(:c, :p)"), {"c": CHANNEL, "p": what})


async def record(
    session: AsyncSession,
    *,
    actor: str,
    action: str,
    kind: str,
    name: str,
    before: dict | None = None,
    after: dict | None = None,
) -> None:
    """Write one change-log row and queue the notice to all gateway copies."""
    session.add(
        ChangeLog(
            actor=actor,
            action=action,
            kind=kind,
            name=name,
            before=scrub(before),
            after=scrub(after),
        )
    )
    await notify(session)
