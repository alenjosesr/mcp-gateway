"""Activity figures come from the per-minute stats, not the raw call log (build log 23)."""

from __future__ import annotations

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from mcpgw import latency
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


async def test_p95_value_through_the_api(stack):
    """Known buckets in, the bucket estimate of the slowest 5% out.

    100 calls in two minutes: 90 at 8 ms and 10 slower than the last bound
    (60 s), the slowest 80 s. The 95th call is halfway through the open last
    bucket, which the slowest call closes: 60 s + (80 s - 60 s) * 5 / 10 = 70 s.
    A row with no buckets, another app's row and a row outside the window
    must not change it.
    """
    db = stack.db_url.rsplit("/", 1)[-1]
    # One fixed minute for every row: with now() per INSERT, a minute boundary
    # between two INSERTs put two rows of one app in the same minute.
    anchor = stack.pg.sql("SELECT date_trunc('minute', now())::text", db=db).strip()

    def row(ago: str, app: str, count: int, max_ms: float, durations: list[float] | None):
        buckets = (
            "'{" + ",".join(map(str, latency.counts_for(durations))) + "}'"
            if durations is not None
            else "NULL"
        )
        stack.pg.sql(  # the values are this test's own constants
            "INSERT INTO call_stats "  # noqa: S608
            "(minute, app, server, tool, result, count, total_ms, max_ms, buckets) "
            f"VALUES (timestamptz '{anchor}' - interval '{ago}', '{app}', 'tickets', "
            f"'get_ticket', 'ok', {count}, 0, {max_ms}, {buckets})",
            db=db,
        )

    row("1 minute", "stats-p95", 90, 8, [8] * 90)
    row("2 minutes", "stats-p95", 10, 80_000, [70_000] * 10)
    row("3 minutes", "stats-p95", 1000, 500_000, None)  # from before 0003
    row("1 minute", "stats-p95-other", 50, 900_000, [900_000] * 50)
    row("2 hours", "stats-p95", 50, 900_000, [900_000] * 50)

    figures = _stats(stack, app="stats-p95")
    assert figures["calls"] == 1100
    assert figures["p95_ms"] == 70_000.0
