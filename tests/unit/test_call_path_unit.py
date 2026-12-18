"""Pure checks on the call path (build log 18)."""

from __future__ import annotations

from mcp.shared.exceptions import MCPError

from mcpgw.gateway.tool import _error_kind, classify
from mcpgw.upstream import StatusLog


def test_a_server_message_about_401_is_not_our_token_refused():
    error = MCPError(-32603, "Client error '401 Unauthorized' for url 'https://api.example.com/x'")
    assert classify(error, StatusLog()) == "other"


def test_error_kind_never_repeats_the_server_message():
    error = MCPError(-32603, "could not find ticket for alice@example.com")
    kind = _error_kind(error, StatusLog())
    assert "alice" not in kind
    assert kind == "MCPError, MCP error -32603"


def test_listen_streams_can_be_closed():
    """Shutdown ends ``subscriptions/listen`` streams through a private FastMCP name.

    If a FastMCP upgrade moves it, this fails here rather than leaving copies
    waiting 35 s on every rollout.
    """
    from fastmcp import FastMCP
    from mcp.server.subscriptions import ListenHandler

    from mcpgw.gateway.server import listen_stream_closer

    closer = listen_stream_closer(FastMCP("contract"))
    assert isinstance(getattr(closer, "__self__", None), ListenHandler)
    closer()
