"""Stopping a copy: not ready at once, calls keep working, then it exits (ADR section 19).

A real ``mcpgw serve`` process gets SIGTERM while a slow call is running. The
platform must see ``/readyz`` turn 503 straight away, so it moves traffic away,
while the copy still answers the running call and new ones for ``MCPGW_DRAIN``.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import time

import httpx2
import pytest
from fastmcp import Client
from mcp.client.subscriptions import SubscriptionLost

from tests.conftest import LOGS
from tests.helpers import Stack, tickets_body

pytestmark = pytest.mark.asyncio(loop_scope="session")

DRAIN_S = 3


@pytest.fixture
def draining(pg, samples):
    """One copy of its own with a short drain, so the shared stacks are left alone."""
    s = Stack(pg, LOGS / "test_shutdown", extra_env={"MCPGW_DRAIN": f"{DRAIN_S}s"}).start(copies=1)
    s.add_server(tickets_body(samples))
    yield s
    s.stop()


async def test_sigterm_drains_before_stopping(draining):
    key = draining.add_app("drained", [{"server": "tickets", "tools": "all-approved"}])
    readyz = f"http://127.0.0.1:{draining.ports[0]}/readyz"
    async with httpx2.AsyncClient(timeout=2) as http:
        assert (await http.get(readyz)).status_code == 200

    answers: list[str] = []

    async def slow() -> None:
        # The SDK lists the tools before it checks a result against its schema, and
        # closing the session sends one more request. Both would come after the
        # drain, when the copy has stopped listening, as it should. So the list is
        # read first, and only the answer counts.
        with contextlib.suppress(Exception):
            async with Client(draining.mcp(), auth=key) as c:
                await c.list_tools()
                result = await c.call_tool("tickets_slow_report", {"seconds": 6})
                answers.append(result.content[0].text)

    running = asyncio.create_task(slow())
    await asyncio.sleep(1.5)  # the call is now waiting on the server
    process = draining.copies[0].process
    process.send_signal(signal.SIGTERM)
    stopped_at = time.monotonic()

    # Not ready at once, while still answering.
    async with httpx2.AsyncClient(timeout=2) as http:
        status = (await http.get(readyz)).status_code
    assert status == 503, "/readyz must report not ready as soon as SIGTERM arrives"

    # A new call during the drain still goes through.
    async with Client(draining.mcp(), auth=key) as c:
        result = await c.call_tool("tickets_search_tickets", {"text": "printer"})
    assert not result.is_error
    assert time.monotonic() - stopped_at < DRAIN_S

    # The running call finishes, after the drain ended, and the copy then exits.
    await running
    assert answers and answers[0].startswith("Report ready after 6"), answers
    code = await asyncio.to_thread(process.wait, 20)
    took = time.monotonic() - stopped_at
    assert DRAIN_S <= took < DRAIN_S + 15, f"exited after {took:.1f} s"
    assert code in (0, -signal.SIGTERM)


async def test_sigterm_closes_streams_that_wait_for_list_changes(draining):
    """A listening app must not hold a stopping copy open for the 35 s calls get."""
    key = draining.add_app("listening", [{"server": "tickets", "tools": "all-approved"}])
    listening = asyncio.Event()
    outcome: list[str] = []

    async def listen() -> None:
        try:
            async with Client(draining.mcp(), auth=key) as c:
                async with c.listen(tools_list_changed=True) as subscription:
                    listening.set()
                    async for _ in subscription:
                        pass
                    outcome.append("closed by the server")
        except SubscriptionLost:
            outcome.append("lost")
        except Exception as error:  # closing the session after the copy stopped
            outcome.append(f"then {type(error).__name__}")

    task = asyncio.create_task(listen())
    await asyncio.wait_for(listening.wait(), 10)
    process = draining.copies[0].process
    process.send_signal(signal.SIGTERM)
    stopped_at = time.monotonic()
    code = await asyncio.to_thread(process.wait, DRAIN_S + 45)
    took = time.monotonic() - stopped_at
    await asyncio.wait_for(task, 10)
    assert DRAIN_S <= took < DRAIN_S + 10, f"exited after {took:.1f} s"
    assert code in (0, -signal.SIGTERM)
    assert outcome and outcome[0] == "closed by the server", outcome
