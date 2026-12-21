"""What the health checks and the call log store, straight against Postgres."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select

from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.migrate import migrate
from mcpgw.db.models import Server, ServerCopy, ToolDefinition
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
