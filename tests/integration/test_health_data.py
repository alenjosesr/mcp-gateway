"""What the health checks and the call log store, straight against Postgres."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, event, select

from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.migrate import migrate
from mcpgw.db.models import CallStats, Server, ServerCopy, ToolDefinition
from mcpgw.gateway.calllog import CallLogWriter, CallRecord
from mcpgw.health import HealthChecker, add_definition
from mcpgw.settings import Settings

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture(scope="module")
def settings(pg, tmp_path_factory):
    keys = tmp_path_factory.mktemp("keys") / "k"
    keys.write_text(Vault.new_key())
    return Settings(database_url=pg.new_database(), encryption_keys_file=keys)


@pytest.fixture(scope="module")
async def db(settings):
    database = Database.connect(settings)
    await migrate(database)
    yield database
    await database.close()


async def test_a_health_check_keeps_a_proposal_for_a_tool_still_pending(db):
    """#39: the live version (pending) is re-read after a proposal; the proposal stays."""
    live = {"name": "lookup", "description": "Looks a thing up."}
    proposed = {"name": "lookup", "description": "Looks a thing up, faster."}
    async with db.session() as session, session.begin():
        server = Server(name="proposals", state="on")
        session.add(server)
        await session.flush()
        await add_definition(session, server, "lookup", live)
        b, created, _ = await add_definition(
            session, server, "lookup", proposed, proposed_by="ci from https://staging/mcp"
        )
        assert created
        # The next tools check reads the live version again.
        a, created, _ = await add_definition(session, server, "lookup", live)
        assert created
        rows = (
            await session.scalars(
                select(ToolDefinition).where(ToolDefinition.server_id == server.id)
            )
        ).all()
    assert {r.id: r.state for r in rows} == {a.id: "pending", b.id: "pending"}


async def test_failing_drafts_do_not_make_the_gateway_suspect_itself(db, settings):
    """#40: 4 servers on (1 failing) and 3 failing drafts is one outage, not ours."""
    now = datetime.now(UTC)
    checker = HealthChecker(settings, db, None, None)  # type: ignore[arg-type]
    async with db.session() as session:  # rolled back at the end
        await session.execute(delete(Server))
        servers = [Server(name=f"on-{i}", state="on") for i in range(4)]
        servers += [Server(name=f"draft-{i}", state="draft") for i in range(3)]
        session.add_all(servers)
        await session.flush()
        broken = [servers[0], *servers[4:]]
        session.add_all(
            ServerCopy(server_id=s.id, url="https://x.invalid/mcp", failures=1, last_check_at=now)
            for s in broken
        )
        await session.flush()
        assert await checker._suspect_ourselves(session, now) is False
        # Most servers that are on failing together still is.
        session.add_all(
            ServerCopy(server_id=s.id, url="https://x.invalid/mcp", failures=1, last_check_at=now)
            for s in servers[1:3]
        )
        await session.flush()
        assert await checker._suspect_ourselves(session, now) is True


def _record(tool: str, result: str = "ok") -> CallRecord:
    return CallRecord(
        datetime.now(UTC), uuid.uuid4(), "app", "srv", tool, result, None, 1.0, "gw1", None
    )


async def test_call_stats_rows_are_upserted_in_key_order(db):
    """#41: two copies taking row locks in arrival order can deadlock; sorted order can't."""
    tools: list[str] = []

    def seen(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO call_stats"):
            tools.extend(p for p in parameters if isinstance(p, str) and p.startswith("order-"))

    writer = CallLogWriter(db, people="none")
    for name in ("order-c", "order-a", "order-b"):
        writer.write(_record(name))
    event.listen(db.engine.sync_engine, "before_cursor_execute", seen)
    try:
        await writer.flush()
    finally:
        event.remove(db.engine.sync_engine, "before_cursor_execute", seen)
    assert tools == ["order-a", "order-b", "order-c"]


async def test_made_up_tool_names_share_one_call_stats_row(db):
    """#49: each random name would be a new stats row per minute; they get an empty name."""
    writer = CallLogWriter(db, people="none")
    for name in ("made-up-1", "made-up-2"):
        writer.write(_record(name, "unknown_tool"))
    await writer.flush()
    async with db.session() as session:
        rows = (
            await session.execute(
                select(CallStats.tool, CallStats.count).where(CallStats.result == "unknown_tool")
            )
        ).all()
    assert [tuple(r) for r in rows] == [("", 2)]
