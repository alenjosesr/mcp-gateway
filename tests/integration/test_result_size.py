"""Results are capped (ADR section 6): a huge answer gets a clear error, not a stuck copy.

The tickets sample's ``big_result`` hook answers with as many kilobytes as
asked; ``compressed_result`` sends its answer gzipped though asked not to.
These copies allow 64 KB (``MCPGW_MAX_RESULT_BYTES``), so the tests don't have
to move megabytes around.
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
        "The result from tickets was larger than the gateway allows (64 KB). "
        "Ask for less, e.g. a narrower search."
    )
    assert after.structured_content["title"] == "Printer on fire"
    assert httpx2.get(f"{stack.url(1)}/readyz").status_code == 200

    async def logged():
        rows = stack.api("GET", "/api/activity/calls", params={"result": "too_large"}).json()[
            "items"
        ]
        return [r for r in rows if r["tool"] == "big_result" and r["app"] == "greedy"]

    rows = await eventually(logged)
    assert len(rows) == 1  # never retried: the server did the work
    assert rows[0]["detail"] == f"more than {LIMIT} bytes"


async def test_a_result_under_the_limit_passes(stack, key):
    async with Client(stack.mcp(0), auth=key) as c:
        result = await c.call_tool("tickets_big_result", {"kilobytes": 16})
    assert result.content[0].text == "x" * 16 * 1024


async def test_refused_answers_count_as_errors_in_the_activity_numbers(stack):
    other = stack.add_app("counted", [{"server": "tickets", "tools": "all-approved"}])
    async with Client(stack.mcp(0), auth=other) as c:
        with pytest.raises(ToolError):
            await c.call_tool("tickets_big_result", {"kilobytes": 512})
        with pytest.raises(ToolError):
            await c.call_tool("tickets_compressed_result", {"kilobytes": 1})

    def refused():
        return [
            r
            for kind in ("too_large", "bad_encoding")
            for r in stack.api("GET", "/api/activity/calls", params={"result": kind}).json()[
                "items"
            ]
        ]

    async def both_logged():
        return {r["result"] for r in refused() if r["app"] == "counted"} == {
            "too_large",
            "bad_encoding",
        }

    await eventually(both_logged)
    rows = refused()

    async def counted():
        # Nothing else fails on this database: every error is a refused answer.
        stats = stack.api("GET", "/api/activity/stats", params={"window": "1h"}).json()
        return stats["errors"] == len(rows)

    await eventually(counted)


async def test_a_compressed_answer_is_refused_and_the_copy_stays_healthy(stack, key):
    """1 MB of gzip can unpack to 1 GB, past any count, so a compressed answer is refused."""
    async with Client(stack.mcp(1), auth=key) as c:
        with pytest.raises(ToolError) as refused:
            # 256 KB unpacked: over the 64 KB limit; a few hundred bytes packed.
            await c.call_tool("tickets_compressed_result", {"kilobytes": 256})
        after = await c.call_tool("tickets_get_ticket", {"number": 2})
    assert str(refused.value) == (
        "tickets answered in a form the gateway doesn't accept (compressed). "
        "An admin must check the server."
    )
    assert after.structured_content["title"] == "VPN drops every hour"
    assert httpx2.get(f"{stack.url(1)}/readyz").status_code == 200

    async def logged():
        rows = stack.api("GET", "/api/activity/calls", params={"result": "bad_encoding"}).json()[
            "items"
        ]
        return [r for r in rows if r["tool"] == "compressed_result" and r["app"] == "greedy"]

    rows = await eventually(logged)
    assert len(rows) == 1  # never retried
    assert rows[0]["detail"] == "Content-Encoding: gzip"
