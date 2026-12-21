"""What the health checks and the call log store, straight against Postgres."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.migrate import migrate
from mcpgw.db.models import Server, ToolDefinition
from mcpgw.health import add_definition
from mcpgw.settings import Settings

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture(scope="module")
async def db(pg, tmp_path_factory):
    keys = tmp_path_factory.mktemp("keys") / "k"
    keys.write_text(Vault.new_key())
    database = Database.connect(Settings(database_url=pg.new_database(), encryption_keys_file=keys))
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
