"""Connected apps are told when the tools they can see change.

An app such as Claude Code keeps its tool list until the gateway says
"the list changed". Changing an app's rules, or switching the app off and on,
changes what it can see, so it must be told, and its next list must show the
change at once, even though lists may be cached for 30 seconds.
"""

from __future__ import annotations

import anyio
import pytest
from fastmcp import Client
from mcp.shared.exceptions import MCPError

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _next_event(subscription, seconds: float = 10.0):
    with anyio.fail_after(seconds):
        return await anext(aiter(subscription))


async def _names(client: Client) -> set[str]:
    return {t.name for t in await client.list_tools()}


async def test_rule_change_tells_the_app_and_the_next_list_shows_it(stack):
    key = stack.add_app("watcher", [{"server": "tickets", "tools": ["get_ticket"]}])
    # The second copy: the change made through the first copy reaches it by LISTEN.
    async with Client(stack.mcp(1), auth=key, cache=True) as c:
        assert await _names(c) == {"tickets_get_ticket"}
        async with c.listen(tools_list_changed=True) as subscription:
            r = stack.api(
                "PUT",
                "/api/apps/watcher/rules",
                json=[{"server": "tickets", "tools": ["get_ticket", "search_tickets"]}],
            )
            assert r.status_code == 200, r.text
            await _next_event(subscription)
            # Right after the notice: the cached list was dropped, the new one is served.
            assert await _names(c) == {"tickets_get_ticket", "tickets_search_tickets"}


async def test_switching_the_app_off_and_on_tells_it(stack):
    key = stack.add_app("toggled", [{"server": "docs", "tools": "all-approved"}])
    async with Client(stack.mcp(1), auth=key, cache=True) as c:
        before = await _names(c)
        assert before and all(n.startswith("docs_") for n in before)
        async with c.listen(tools_list_changed=True) as subscription:
            assert stack.api("PATCH", "/api/apps/toggled", json={"state": "off"}).is_success
            await _next_event(subscription)
            # Switched off: the key no longer works, so the app sees nothing.
            with pytest.raises(MCPError):
                await c.list_tools()
            assert stack.api("PATCH", "/api/apps/toggled", json={"state": "on"}).is_success
            await _next_event(subscription)
            assert await _names(c) == before
