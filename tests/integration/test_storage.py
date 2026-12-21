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


async def test_try_it_runs_are_counted_through_their_partial_index(pg, tmp_path):
    """The context budget subtracts Try it runs without reading the app's whole call log.

    Also: 0008's downgrade removes the index and the column again.
    """
    from datetime import UTC, datetime, timedelta

    from alembic import command
    from sqlalchemy import text
    from sqlalchemy.dialects import postgresql

    from mcpgw.api.apps import _try_it_runs
    from mcpgw.db.migrate import alembic_config

    keys = tmp_path / "k"
    keys.write_text(Vault.new_key())
    db = Database.connect(_settings(pg.new_database(), keys))
    try:
        await migrate(db)
        query = _try_it_runs("busy", datetime.now(UTC) - timedelta(days=30)).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
        async with db.engine.connect() as conn:
            # A busy app: 20,000 calls of its own, 20 Try it runs.
            await conn.execute(
                text(
                    "INSERT INTO call_log (ts, id, app, server, tool, result, duration_ms, via) "
                    "SELECT now() - i * interval '1 second', gen_random_uuid(), 'busy', "
                    "'tickets', 'get_ticket', 'ok', 1, "
                    "CASE WHEN i % 1000 = 0 THEN 'try_it' END FROM generate_series(1, 20000) i"
                )
            )
            await conn.execute(text("ANALYZE call_log"))
            children = set(
                await conn.scalars(
                    text(
                        "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                        "WHERE i.inhparent = 'ix_call_log_try_it'::regclass"
                    )
                )
            )
            plan = "\n".join(await conn.scalars(text(f"EXPLAIN {query}")))
            assert children and any(name in plan for name in children), plan
            assert (await conn.execute(text(str(query)))).all() == [("tickets", "get_ticket", 20)]
            await conn.rollback()

            def to_0007(sync):
                config = alembic_config()
                config.attributes["connection"] = sync
                command.downgrade(config, "0007")

            await conn.run_sync(to_0007)
            await conn.commit()
            left = await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_indexes WHERE indexname = 'ix_call_log_try_it' "
                    "UNION ALL SELECT count(*) FROM information_schema.columns "
                    "WHERE table_name = 'call_log' AND column_name = 'via'"
                )
            )
            assert left == 0
        await migrate(db)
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
        keepers = [TokenKeeper(db, vault) for db in dbs]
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


async def _partitions(db: Database) -> set[str]:
    from sqlalchemy import text

    async with db.engine.connect() as conn:
        rows = await conn.scalars(
            text(
                "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'call_log'"
            )
        )
        return set(rows)


async def test_a_day_already_in_the_default_partition_does_not_stop_the_others(pg, tmp_path):
    """Audit finding 5 (#37): after a long outage, control must still start.

    A day's calls landed in ``call_log_default`` while no control copy ran, so
    Postgres refuses that day's partition. That used to abort the one
    transaction for all eight days, and the lifespan call crashed control.
    """
    import uuid
    from datetime import UTC, date, datetime, timedelta

    from sqlalchemy import text

    from mcpgw.maintenance import AHEAD_DAYS, ensure_partitions, partition_name

    keys = tmp_path / "k"
    keys.write_text(Vault.new_key())
    url = pg.new_database()
    db = Database.connect(_settings(url, keys))
    try:
        await migrate(db)
        today = date(2031, 3, 1)  # far ahead: no partitions exist yet
        stranded = today + timedelta(days=2)
        async with db.engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO call_log (ts, id, result, duration_ms) VALUES (:ts, :id, 'ok', 1)"
                ),
                {"ts": datetime.combine(stranded, datetime.min.time(), UTC), "id": uuid.uuid4()},
            )

        assert await ensure_partitions(db, today) == 1  # no exception
        days = [today + timedelta(days=n) for n in range(AHEAD_DAYS + 1)]
        expected = {partition_name(d) for d in days if d != stranded}
        made = await _partitions(db)
        assert expected <= made and partition_name(stranded) not in made

        # Two control copies starting together on the same days don't race.
        other = Database.connect(_settings(url, keys))
        try:
            later = today + timedelta(days=30)
            failed = await asyncio.gather(
                ensure_partitions(db, later), ensure_partitions(other, later)
            )
            assert failed == [0, 0]
        finally:
            await other.close()
        assert {partition_name(later + timedelta(days=n)) for n in range(8)} <= await _partitions(
            db
        )
    finally:
        await db.close()


async def test_sslmode_in_the_database_url_works_for_every_connection(pg, tmp_path):
    """Issue #65: ``?sslmode=`` reaches the SQLAlchemy pools and the LISTEN connection alike.

    The test Postgres has no TLS, so ``disable`` must connect everywhere and
    ``require`` must fail everywhere for want of TLS, not for an unknown option.
    """
    import asyncpg
    from sqlalchemy import text

    keys = tmp_path / "k"
    keys.write_text(Vault.new_key())
    url = pg.new_database()
    sep = "&" if "?" in url else "?"

    off = _settings(f"{url}{sep}sslmode=disable", keys)
    db = Database.connect(off)
    try:
        for engine in (db.engine, db.renewal_engine):
            async with engine.connect() as conn:
                assert await conn.scalar(
                    text("SELECT NOT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
                )
    finally:
        await db.close()
    listen = await asyncpg.connect(off.asyncpg_url, timeout=5)
    await listen.close()

    on = _settings(f"{url}{sep}sslmode=require", keys)
    db = Database.connect(on)
    try:
        for engine in (db.engine, db.renewal_engine):
            with pytest.raises(ConnectionError, match="SSL"):
                async with engine.connect():
                    pass
    finally:
        await db.close()
    with pytest.raises(ConnectionError, match="SSL"):
        await asyncpg.connect(on.asyncpg_url, timeout=5)
