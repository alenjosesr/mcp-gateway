"""The database side: migrations match the models, and the token renewal lock."""

from __future__ import annotations

import asyncio

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import select

from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.migrate import migrate
from mcpgw.db.models import Base, SignIn
from mcpgw.registry.snapshot import _sign_in
from mcpgw.settings import Settings
from mcpgw.sign_in.renewal import TokenKeeper
from tests.helpers import tickets_body

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _settings(url: str, keys) -> Settings:
    return Settings(database_url=url, encryption_keys_file=keys)


async def test_migration_matches_models(pg, tmp_path):
    keys = tmp_path / "k"
    keys.write_text(Vault.new_key())
    db = Database.connect(_settings(pg.new_database(), keys))
    try:
        await migrate(db)
        await migrate(db)  # running twice is harmless

        def diff(conn):
            return compare_metadata(MigrationContext.configure(conn), Base.metadata)

        async with db.engine.connect() as conn:
            changes = await conn.run_sync(diff)
        # The partitioned call_log's default partition isn't in the models on purpose.
        changes = [c for c in changes if "call_log_default" not in str(c)]
        assert changes == [], changes
    finally:
        await db.close()


async def test_a_database_at_an_older_revision_is_brought_up_to_date(pg, tmp_path):
    """Build log 19: a column added to 0001 would never reach databases already at 0001."""
    from alembic import command
    from sqlalchemy import text

    from mcpgw.db.migrate import alembic_config

    keys = tmp_path / "k"
    keys.write_text(Vault.new_key())
    db = Database.connect(_settings(pg.new_database(), keys))
    try:

        def to_0001(conn):
            config = alembic_config()
            config.attributes["connection"] = conn
            command.upgrade(config, "0001")

        async with db.engine.connect() as conn:
            await conn.run_sync(to_0001)
            await conn.commit()
        await migrate(db)
        async with db.engine.connect() as conn:
            columns = await conn.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'sign_in_token'"
                )
            )
            assert "sign_in_version" in set(columns)
    finally:
        await db.close()


async def test_migration_waits_for_another_copy_longer_than_the_driver_limit(pg, tmp_path):
    """Two pods start together: the second waits for the first (8 s, over the 6 s limit)."""
    from sqlalchemy import text

    from mcpgw.db.migrate import MIGRATION_LOCK

    keys = tmp_path / "k"
    keys.write_text(Vault.new_key())
    db = Database.connect(_settings(pg.new_database(), keys))
    try:
        async with db.engine.connect() as holder:
            await holder.execute(text("SELECT pg_advisory_lock(:k)"), {"k": MIGRATION_LOCK})
            waiting = asyncio.create_task(migrate(db))
            await asyncio.sleep(8)
            assert not waiting.done()
            await holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": MIGRATION_LOCK})
            await holder.commit()
        await asyncio.wait_for(waiting, 30)
    finally:
        await db.close()


async def test_sixteen_renewals_in_two_processes_fetch_once(stack, samples):
    """The ADR's test: without the lock 16 fetches, with it 1."""
    stack.add_server(tickets_body(samples, name="lockcheck"), approve=False, on=False)
    settings = _settings(stack.db_url, stack.keys_file)
    vault = Vault.from_file(stack.keys_file)
    dbs = [Database.connect(settings), Database.connect(settings)]
    try:
        async with dbs[0].session() as s:
            row = await s.scalar(select(SignIn).where(SignIn.name == "lockcheck-token"))
            # Start from no token at all, as after a save.
            await s.execute(
                SignIn.__table__.update()
                .where(SignIn.id == row.id)
                .values(updated_at=row.updated_at)
            )
            from mcpgw.db.models import SignInToken

            await s.execute(SignInToken.__table__.delete().where(SignInToken.sign_in_id == row.id))
            await s.commit()
        snap = _sign_in(row, vault)
        keepers = [TokenKeeper(db, vault, resource=None) for db in dbs]
        hosts = stack.api("GET", "/api/settings").json()["hosts"]
        from mcpgw.egress import HostRule

        for k in keepers:
            k.hosts = {h["host"]: HostRule(h["host"], h["kind"], h["allow_http"]) for h in hosts}
        before = samples.token_stats()["fetches"]
        results = await asyncio.gather(*(keepers[i % 2].get(snap) for i in range(16)))
        assert len({r.token.reveal() for r in results}) == 1
        assert samples.token_stats()["fetches"] - before == 1
        assert sum(k.fetches for k in keepers) == 1
    finally:
        for db in dbs:
            await db.close()
        stack.api("DELETE", "/api/servers/lockcheck")
