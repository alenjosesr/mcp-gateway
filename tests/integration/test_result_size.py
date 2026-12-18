"""Results are capped (ADR section 6): a huge answer gets a clear error, not a stuck copy.

The tickets sample's ``big_result`` hook answers with as many kilobytes as
asked. These copies allow 64 KB (``MCPGW_MAX_RESULT_BYTES``), so the test
doesn't have to move megabytes around.
"""

from __future__ import annotations

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from tests.conftest import LOGS
from tests.helpers import Stack, eventually, tickets_body

pytestmark = pytest.mark.asyncio(loop_scope="session")
LIMIT = 64 * 1024


@pytest.fixture(scope="module")
def stack(pg, samples):
    """Two copies with a 64 KB result limit, and the tickets sample."""
    s = Stack(pg, LOGS / "test_result_size", {"MCPGW_MAX_RESULT_BYTES": str(LIMIT)}).start()
    s.add_server(tickets_body(samples))
    yield s
    s.stop()


@pytest.fixture(scope="module")
def key(stack):
    return stack.add_app("greedy", [{"server": "tickets", "tools": "all-approved"}])


async def test_a_result_over_the_limit_gets_a_clear_error_and_the_copy_stays_healthy(stack, key):
    async with Client(stack.mcp(1), auth=key) as c:
        with pytest.raises(ToolError) as refused:
            await c.call_tool("tickets_big_result", {"kilobytes": 2048})
        # The same copy answers the next call as usual.
        after = await c.call_tool("tickets_get_ticket", {"number": 1})
    assert str(refused.value) == (
        "tickets's result was larger than the gateway allows (64 KB). "
        "Ask for less, e.g. a narrower search."
    )
    assert after.structured_content["title"] == "Printer on fire"
    assert httpx2.get(f"{stack.url(1)}/readyz").status_code == 200

    async def logged():
        rows = stack.api("GET", "/api/activity/calls", params={"result": "too_large"}).json()
        return [r for r in rows if r["tool"] == "big_result" and r["app"] == "greedy"]

    rows = await eventually(logged)
    assert len(rows) == 1  # never retried: the server did the work
    assert rows[0]["detail"] == f"more than {LIMIT} bytes"


async def test_a_result_under_the_limit_passes(stack, key):
    async with Client(stack.mcp(0), auth=key) as c:
        result = await c.call_tool("tickets_big_result", {"kilobytes": 16})
    assert result.content[0].text == "x" * 16 * 1024


async def test_too_large_counts_as_an_error_in_the_activity_numbers(stack, key):
    async with Client(stack.mcp(0), auth=key) as c:
        with pytest.raises(ToolError):
            await c.call_tool("tickets_big_result", {"kilobytes": 512})

    async def counted():
        # Nothing else fails on this database, so every error is a too-large result.
        rows = stack.api("GET", "/api/activity/calls", params={"result": "too_large"}).json()
        errors = stack.api("GET", "/api/activity/stats", params={"window": "1h"}).json()["errors"]
        return rows and errors == len(rows)

    await eventually(counted)
