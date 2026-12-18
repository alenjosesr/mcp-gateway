"""Pure checks on the call path (build log 18) and the result size limit."""

from __future__ import annotations

import httpx2
import pytest
from fastmcp.tools.base import ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import TextContent

from mcpgw.gateway import errors
from mcpgw.gateway.tool import _error_kind, classify, result_size
from mcpgw.upstream import SizeLimit, StatusLog, TooLarge


def test_a_server_message_about_401_is_not_our_token_refused():
    error = MCPError(-32603, "Client error '401 Unauthorized' for url 'https://api.example.com/x'")
    assert classify(error, StatusLog()) == "other"


def test_error_kind_never_repeats_the_server_message():
    error = MCPError(-32603, "could not find ticket for alice@example.com")
    kind = _error_kind(error, StatusLog())
    assert "alice" not in kind
    assert kind == "MCPError, MCP error -32603"


async def test_a_large_answer_is_cut_off_while_it_is_read():
    """The size limit stops reading early, so a huge answer is never held in memory."""
    sent = 0

    async def body():
        nonlocal sent
        for _ in range(1000):  # 64 MB if read to the end
            sent += 65536
            yield b"x" * 65536

    def handler(request):
        return httpx2.Response(200, content=body())

    limit = SizeLimit(256 * 1024)
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), event_hooks={"response": [limit.hook]}
    ) as client:
        with pytest.raises(TooLarge):
            await client.get("http://server.example/mcp")
    assert limit.exceeded
    assert sent <= 256 * 1024 + 65536


async def test_an_answer_within_the_limit_is_read_whole():
    limit = SizeLimit(1024)
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, content=b"y" * 1024))
    async with httpx2.AsyncClient(
        transport=transport, event_hooks={"response": [limit.hook]}
    ) as client:
        response = await client.get("http://server.example/mcp")
    assert response.content == b"y" * 1024
    assert not limit.exceeded


def test_result_size_counts_content_and_structured_content():
    small = ToolResult(content=[TextContent(type="text", text="hi")])
    big = ToolResult(
        content=[TextContent(type="text", text="hi")], structured_content={"x": "z" * 5000}
    )
    assert result_size(small) < 100
    assert result_size(big) > 5000


def test_too_large_tells_the_model_to_ask_for_less():
    refused = errors.too_large("tickets", 1024 * 1024)
    assert refused.code == "too_large"
    assert refused.text == (
        "tickets's result was larger than the gateway allows (1 MB). "
        "Ask for less, e.g. a narrower search."
    )
    assert errors.too_large("docs", 64 * 1024).text.startswith(
        "docs's result was larger than the gateway allows (64 KB)."
    )
