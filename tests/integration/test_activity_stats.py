"""Activity figures come from the per-minute stats, not the raw call log (build log 23)."""

from __future__ import annotations

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from tests.helpers import eventually

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture(scope="module")
def keys(stack):
    return {
        "stats-tickets": stack.add_app(
            "stats-tickets", [{"server": "tickets", "tools": "all-approved"}]
        ),
        "stats-docs": stack.add_app("stats-docs", [{"server": "docs", "tools": "all-approved"}]),
    }


def _calls(stack, **params):
    """An async check for ``eventually``: the call count matching ``params``."""

    async def check():
        return _stats(stack, **params)["calls"]

    return check


def _count_is(stack, n: int, **params):
    async def check():
        return _stats(stack, **params)["calls"] == n

    return check


def _stats(stack, **params) -> dict:
    r = stack.api("GET", "/api/activity/stats", params={"window": "1h", **params})
    assert r.status_code == 200, r.text
    return r.json()


async def test_filters_narrow_every_figure_and_p95_comes_from_buckets(stack, keys):
    # Two batches for the same app, so one stats row is written and then added to.
    for _ in range(2):
        async with Client(stack.mcp(0), auth=keys["stats-tickets"]) as c:
            for n in (1, 2, 3):
                await c.call_tool("tickets_get_ticket", {"number": n})
        await eventually(_calls(stack, app="stats-tickets"), timeout=10)
    async with Client(stack.mcp(1), auth=keys["stats-docs"]) as c:
        await c.call_tool("docs_search_docs", {"text": "gateway"})
        with pytest.raises(ToolError):
            await c.call_tool("tickets_get_ticket", {"number": 1})  # not allowed

    await eventually(_count_is(stack, 6, app="stats-tickets"), timeout=10)
    await eventually(_count_is(stack, 2, app="stats-docs"), timeout=10)

    tickets = _stats(stack, app="stats-tickets")
    assert [s["name"] for s in tickets["by_app"]] == ["stats-tickets"]
    assert [s["name"] for s in tickets["by_server"]] == ["tickets"]
    assert tickets["p95_ms"] is not None and tickets["p95_ms"] > 0

    docs_server = _stats(stack, server="docs")
    assert {s["name"] for s in docs_server["by_server"]} == {"docs"}
    assert sum(s["calls"] for s in docs_server["by_app"] if s["name"] == "stats-docs") == 1

    nobody = _stats(stack, app="no-such-app")
    assert nobody["calls"] == 0 and nobody["p95_ms"] is None and nobody["series"] == []

    # Every stats row's buckets add up to its count, across both batches.
    db = stack.db_url.rsplit("/", 1)[-1]
    rows = stack.pg.sql(
        "SELECT count, (SELECT sum(n) FROM unnest(buckets) n) FROM call_stats "
        "WHERE app = 'stats-tickets'",
        db=db,
    )
    pairs = [line.split("|") for line in rows.splitlines()]
    assert pairs and all(count == total for count, total in pairs), pairs
