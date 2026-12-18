"""Schema migrations and the start-up key check.

Why this exists: several pods may start at once (ADR section 19), so the
migration runs behind a Postgres advisory lock. A release only adds to the
schema, and a copy that finds a database newer than itself logs that and
carries on, so a rollback works (section 17).
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.models import Installation

log = logging.getLogger("mcpgw.migrate")
MIGRATION_LOCK = 0x6D637067  # "mcpg"
_DIR = Path(__file__).parent / "migrations"


def alembic_config() -> Config:
    """An Alembic config that points at our bundled migrations."""
    config = Config()
    config.set_main_option("script_location", str(_DIR))
    return config


def _upgrade(sync_conn, config: Config) -> None:
    script = ScriptDirectory.from_config(config)
    current = MigrationContext.configure(sync_conn).get_current_revision()
    known = {rev.revision for rev in script.walk_revisions()}
    if current is not None and current not in known:
        log.warning(
            "The database schema (%s) is newer than this copy. Carrying on, because a "
            "release only adds to the schema.",
            current,
        )
        return
    config.attributes["connection"] = sync_conn
    command.upgrade(config, "head")


async def migrate(db: Database, wait_s: float = 600) -> None:
    """Bring the schema to the newest version, one copy at a time.

    Waits for another copy's migration by trying the lock once a second. A
    blocking ``pg_advisory_lock`` would be cut off by the driver's per-statement
    time limit (6 s, see ``engine.py``) and fail the start-up.
    """
    async with db.engine.connect() as conn:
        await conn.execute(text("SET statement_timeout = 0"))
        await conn.execute(text("SET lock_timeout = 0"))
        deadline = time.monotonic() + wait_s
        while not await conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": MIGRATION_LOCK}):
            if time.monotonic() > deadline:
                raise RuntimeError(f"another copy held the migration lock for {wait_s:.0f} s")
            log.info("Another copy is migrating the database; waiting.")
            await asyncio.sleep(1)
        try:
            await conn.run_sync(_upgrade, alembic_config())
            await conn.commit()
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MIGRATION_LOCK})
            await conn.commit()


async def check_key(db: Database, vault: Vault) -> None:
    """Prove the encryption key matches this database, or create the check value on first start.

    A rollout with the wrong key would otherwise look healthy while every
    server is left out of the snapshot (ADR section 4).
    """
    async with db.session() as session, session.begin():
        row = await session.scalar(select(Installation).with_for_update())
        if row is None:
            session.add(Installation(id=1, check_value=vault.check_value()))
            log.info("Stored the encryption key check value for a new installation.")
            return
        vault.verify_check_value(row.check_value)


async def is_current(conn: AsyncConnection) -> bool:
    """Whether the schema is at the newest migration this code knows."""
    script = ScriptDirectory.from_config(alembic_config())

    def current(sync_conn):
        return MigrationContext.configure(sync_conn).get_current_revision()

    return await conn.run_sync(current) == script.get_current_head()
