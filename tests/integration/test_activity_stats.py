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


async def test_rows_from_before_buckets_still_work(stack, keys):
    """A database upgraded to 0003 has stats rows with no buckets (NULL).

    Calls in the same minute add to such a row: the count keeps the old calls,
    the buckets start from zero, and the percentile uses only the counted ones.
    """
    db = stack.db_url.rsplit("/", 1)[-1]
    stack.pg.sql(
        "INSERT INTO call_stats (minute, app, server, tool, result, count, total_ms, max_ms) "
        "VALUES (date_trunc('minute', now()), 'stats-old', 'tickets', 'get_ticket', 'ok', "
        "5, 50, 20)",
        db=db,
    )
    key = stack.add_app("stats-old", [{"server": "tickets", "tools": "all-approved"}])
    async with Client(stack.mcp(0), auth=key) as c:
        await c.call_tool("tickets_get_ticket", {"number": 1})
        await c.call_tool("tickets_get_ticket", {"number": 2})

    async def counted():
        row = stack.pg.sql(
            "SELECT sum(count), sum((SELECT sum(n) FROM unnest(buckets) n)) FROM call_stats "
            "WHERE app = 'stats-old'",
            db=db,
        )
        return row == "7|2"

    await eventually(counted, timeout=10)
    figures = _stats(stack, app="stats-old")
    assert figures["calls"] == 7
    assert figures["p95_ms"] is not None
