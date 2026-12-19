"""What a careless or hostile server, or a careless app, can do through a call.

Each test here comes from the independent reviews (build log 18). The tickets
sample's test hooks play the server: ``seen_meta``, ``ask_app``,
``fail_with_text`` and ``echo_auth_resource``.
"""

from __future__ import annotations

import json

import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.exceptions import ToolError

from tests.helpers import eventually

pytestmark = pytest.mark.asyncio(loop_scope="session")

MODES = ["2026-07-28", "legacy"]  # the newest protocol, and the older handshake


@pytest.fixture(scope="module")
def key(stack):
    return stack.add_app("careful", [{"server": "tickets", "tools": "all-approved"}])


class FrontApp:
    """An app that would answer everything: it records what reached it."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    async def sampling(self, messages, params, context):
        self.asked.append(("sampling", str(messages)))
        return "the app's model says hello"

    async def elicitation(self, message, response_type, params, context):
        self.asked.append(("elicitation", message))
        return ElicitResult(action="accept", content={"queue": "it"})

    def client(self, url: str, key: str, mode: str) -> Client:
        return Client(
            url,
            auth=key,
            mode=mode,
            sampling_handler=self.sampling,
            elicitation_handler=self.elicitation,
            roots=["file:///home/someone/secret-project"],
        )


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["sampling", "roots", "url"])
async def test_server_cannot_ask_for_the_model_folders_or_links(stack, key, mode, kind):
    app = FrontApp()
    async with app.client(stack.mcp(1), key, mode) as c:
        if mode == "legacy" and kind == "url":
            # Older protocol: our own handler declines the link, the call goes on.
            await c.call_tool("tickets_ask_app", {"kind": kind})
        else:
            with pytest.raises(ToolError):
                await c.call_tool("tickets_ask_app", {"kind": kind})
    assert app.asked == [], f"{kind} reached the app on {mode}"


async def test_form_questions_pass_with_the_server_name_in_front(stack, key):
    app = FrontApp()
    async with app.client(stack.mcp(1), key, "2026-07-28") as c:
        result = await c.call_tool("tickets_ask_app", {"kind": "form"})
    assert app.asked == [("elicitation", "[tickets] Which queue?")]
    assert "got answers" in result.content[0].text


async def test_older_apps_get_no_questions_through_a_stateless_gateway(stack, key):
    """Build log 18: the older handshake needs a session for questions mid-call.

    Gateway copies keep no session state (ADR D5), so the call fails cleanly
    and nothing reaches the app.
    """
    app = FrontApp()
    async with app.client(stack.mcp(1), key, "legacy") as c:
        with pytest.raises(ToolError, match="back-channel"):
            await c.call_tool("tickets_ask_app", {"kind": "form"})
    assert app.asked == []


async def test_app_meta_is_cut_to_progress_and_tracing(stack, key):
    async with Client(stack.mcp(1), auth=key) as c:
        result = await c.call_tool(
            "tickets_seen_meta",
            {},
            meta={"user": "ceo@example.com", "progressToken": "p1", "role": "admin"},
        )
    seen = result.data
    text = json.dumps(seen)
    assert "ceo@example.com" not in text and "role" not in seen
    assert "progressToken" in seen  # the client numbers it itself


async def test_server_error_mentioning_401_is_not_a_refused_token(stack, samples, key):
    """The tool ran and failed; renewing our token and running it again would be wrong."""
    before = samples.token_stats()["fetches"]
    async with Client(stack.mcp(1), auth=key) as c:
        with pytest.raises(ToolError) as refused:
            await c.call_tool("tickets_fail_with_text", {})
    assert "not available right now" not in str(refused.value)
    assert samples.token_stats()["fetches"] == before

    async def logged():
        rows = stack.api("GET", "/api/activity/calls", params={"app": "careful"}).json()["items"]
        row = next((r for r in rows if r["tool"] == "fail_with_text"), None)
        return (
            row
            # FastMCP servers report it as a tool error, SDK servers as a protocol
            # error (tests/unit/test_call_path_unit.py). Neither is a sign-in problem.
            and row["result"] in ("tool_error", "upstream_error")
            and "api.example.com" not in (row.get("detail") or "")
        )

    await eventually(logged)


async def test_credentials_are_masked_in_embedded_resources(stack, key):
    async with Client(stack.mcp(1), auth=key) as c:
        result = await c.call_tool("tickets_echo_auth_resource", {})
    text = json.dumps([item.model_dump(mode="json") for item in result.content])
    assert "you sent Bearer ***" in text


async def test_a_huge_tool_name_does_not_stop_the_call_log(stack, key):
    async with Client(stack.mcp(1), auth=key) as c:
        with pytest.raises(ToolError, match="Unknown tool"):
            await c.call_tool("x" * 5000, {})
        await c.call_tool("tickets_get_ticket", {"number": 3})

    async def both_logged():
        rows = stack.api("GET", "/api/activity/calls", params={"app": "careful"}).json()["items"]
        long = [r for r in rows if r["tool"] and r["tool"].startswith("xxx")]
        normal = [r for r in rows if r["tool"] == "get_ticket"]
        return long and len(long[0]["tool"]) <= 200 and normal

    await eventually(both_logged, timeout=10)


@pytest.mark.parametrize("mode", MODES)
async def test_progress_reaches_the_app_as_numbers_without_the_server_text(stack, key, mode):
    """Audit finding 6 (#38): FastMCP's default handler forwarded the progress text unmasked.

    The server repeats the gateway's token in its progress message; the app
    sees how far the call is, but no text.
    """
    seen: list[tuple[float, float | None, str | None]] = []

    async def progress(value: float, total: float | None, message: str | None) -> None:
        seen.append((value, total, message))

    async with Client(stack.mcp(1), auth=key, mode=mode, progress_handler=progress) as c:
        result = await c.call_tool("tickets_progress_with_auth", {})
    assert result.content[0].text == "done"
    assert seen == [(1, 2, None)]
