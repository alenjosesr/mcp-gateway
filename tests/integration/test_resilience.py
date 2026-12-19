"""Rule 4 (ADR section 22) and section 20: what apps see when parts fail.

This module uses its own Postgres container, because it freezes it.
``MCPGW_MAX_STALE`` is 30 s here (the minimum) instead of 5 minutes, so the test
covers both sides of the limit in about a minute.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from tests.conftest import LOGS
from tests.helpers import Postgres, Stack, docs_body, eventually, tickets_body

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture(scope="module")
def own_pg():
    """A Postgres only this module uses."""
    server = Postgres() if not __import__("os").environ.get("MCPGW_TEST_DATABASE_URL") else None
    if server is None:
        pytest.skip("needs its own Postgres container (unset MCPGW_TEST_DATABASE_URL)")
    yield server
    server.close()


@pytest.fixture(scope="module")
def chaos(own_pg, samples):
    """Two copies with a short stale limit."""
    s = Stack(own_pg, LOGS / "test_resilience", extra_env={"MCPGW_MAX_STALE": "30s"}).start()
    s.add_server(tickets_body(samples))
    s.add_server(docs_body(samples))
    s.key = s.add_app(
        "bot",
        [
            {"server": "tickets", "tools": "all-approved"},
            {"server": "docs", "tools": "all-approved"},
        ],
    )
    yield s
    s.stop()


async def _call(url: str, key: str):
    async with Client(url, auth=key, timeout=20) as c:
        return (await c.call_tool("tickets_get_ticket", {"number": 1})).data


async def test_4_control_and_database_away(chaos, own_pg):
    # Warm both copies: snapshot loaded and a token in memory.
    for copy in (0, 1):
        assert (await _call(chaos.mcp(copy), chaos.key))["number"] == 1

    # Stop the control role (copy 0 runs control + gateway). Copy 1 carries on.
    chaos.copies[0].stop()
    assert (await _call(chaos.mcp(1), chaos.key))["number"] == 1

    # Freeze Postgres as well. Under MCPGW_MAX_STALE, nothing changes for apps.
    own_pg.pause()
    try:
        started = time.monotonic()
        for _ in range(3):
            assert (await _call(chaos.mcp(1), chaos.key))["number"] == 1
            await asyncio.sleep(3)
        # Past the limit, calls are refused with a clear message, never let through.
        await asyncio.sleep(max(0.0, 33 - (time.monotonic() - started)))
        with pytest.raises(ToolError, match="The gateway is not available right now"):
            await _call(chaos.mcp(1), chaos.key)
    finally:
        own_pg.unpause()

    async def recovered():
        return (await _call(chaos.mcp(1), chaos.key))["number"] == 1

    await eventually(recovered, timeout=30, interval=1)
    chaos.restart_copy(0)
    assert (await _call(chaos.mcp(0), chaos.key))["number"] == 1
    calls = chaos.api("GET", "/api/activity/calls", params={"result": "stale"}).json()["items"]
    assert calls, "the refused call reached the call log after the database came back"


async def test_token_refused_by_server_is_renewed_once(chaos, samples):
    """The server drops our token early: renew, retry once, the app notices nothing."""
    await _call(chaos.mcp(1), chaos.key)
    before = samples.token_stats()["fetches"]
    samples.control_tokens(revoke_all=True)
    assert (await _call(chaos.mcp(1), chaos.key))["number"] == 1
    assert samples.token_stats()["fetches"] == before + 1


async def test_second_revocation_within_a_minute_is_renewed_too(chaos, samples):
    """Build log 14: the once-a-minute limit blocked a real revocation.

    Both copies use the token, then it is revoked twice in a row. Each time the
    first copy renews and the other picks up that token from the database, so
    there is one fetch per revocation, and no call fails.
    """
    for _ in range(2):
        await _call(chaos.mcp(0), chaos.key)
        await _call(chaos.mcp(1), chaos.key)
        before = samples.token_stats()["fetches"]
        samples.control_tokens(revoke_all=True)
        assert (await _call(chaos.mcp(1), chaos.key))["number"] == 1
        assert (await _call(chaos.mcp(0), chaos.key))["number"] == 1
        assert samples.token_stats()["fetches"] == before + 1


async def test_token_service_down_old_token_still_used(chaos, samples):
    await _call(chaos.mcp(0), chaos.key)
    samples.control_tokens(fail=True)
    try:
        assert (await _call(chaos.mcp(0), chaos.key))["number"] == 1
    finally:
        samples.control_tokens(fail=False)


async def test_timeout_is_not_retried_and_says_check_first(chaos):
    assert chaos.api("PATCH", "/api/servers/tickets", json={"timeout_s": 1}).status_code == 200
    try:
        await asyncio.sleep(0.5)
        async with Client(chaos.mcp(1), auth=chaos.key, timeout=20) as c:
            started = time.monotonic()
            with pytest.raises(ToolError, match=r"may have happened\. Check before repeating"):
                await c.call_tool("tickets_slow_report", {"seconds": 3})
            assert time.monotonic() - started < 2.5  # one attempt, not two
    finally:
        chaos.api("PATCH", "/api/servers/tickets", json={"timeout_s": 30})


async def test_rate_limit(chaos):
    key = chaos.add_app("tiny", [{"server": "docs", "tools": "all-approved"}], calls_per_minute=2)

    async def ready():
        async with Client(chaos.mcp(1), auth=key) as c:
            return any(t.name == "docs_get_page" for t in await c.list_tools())

    await eventually(ready)
    async with Client(chaos.mcp(1), auth=key) as c:
        await c.call_tool("docs_get_page", {"name": "vpn"})
        await c.call_tool("docs_get_page", {"name": "vpn"})
        with pytest.raises(ToolError, match="Too many calls"):
            await c.call_tool("docs_get_page", {"name": "vpn"})


async def test_switching_off_reaches_all_copies_fast(chaos):
    key = chaos.add_app("short-lived", [{"server": "docs", "tools": "all-approved"}])

    async def can_list(copy):
        try:
            async with Client(chaos.mcp(copy), auth=key) as c:
                await c.list_tools()
                return True
        except Exception:
            return False

    await eventually(lambda: can_list(1))
    started = time.monotonic()
    assert chaos.api("PATCH", "/api/apps/short-lived", json={"state": "off"}).status_code == 200

    async def refused_everywhere():
        return not await can_list(0) and not await can_list(1)

    await eventually(refused_everywhere, timeout=10, interval=0.1)
    assert time.monotonic() - started < 3, "switching off took longer than a few seconds"


async def test_server_down_then_back(chaos, samples):
    """Kill the docs server: calls get a clear message; tools return by themselves."""
    docs = next(p for p in samples.procs if p.name == "docs")
    docs.stop()
    try:
        async with Client(chaos.mcp(1), auth=chaos.key) as c:
            with pytest.raises(ToolError, match="docs is not available right now"):
                await c.call_tool("docs_get_page", {"name": "vpn"})

        async def marked_down():
            servers = {s["name"]: s for s in chaos.api("GET", "/api/servers").json()}
            return servers["docs"]["status"] == "down"

        await eventually(marked_down, timeout=20, interval=0.5)
    finally:
        docs.start()

    async def back():
        async with Client(chaos.mcp(1), auth=chaos.key) as c:
            return (await c.call_tool("docs_get_page", {"name": "vpn"})).data

    await eventually(back, timeout=20, interval=0.5)
