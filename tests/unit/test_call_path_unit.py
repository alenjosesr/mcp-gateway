"""Pure checks on the call path (build log 18)."""

from __future__ import annotations

import uuid

import mcp_types
from mcp.shared.exceptions import MCPError

from mcpgw.gateway.capabilities import honest
from mcpgw.gateway.tool import GatewayTool, _error_kind, classify
from mcpgw.registry.snapshot import ToolSnap
from mcpgw.upstream import StatusLog


def test_a_server_message_about_401_is_not_our_token_refused():
    error = MCPError(-32603, "Client error '401 Unauthorized' for url 'https://api.example.com/x'")
    assert classify(error, StatusLog()) == "other"


def test_error_kind_never_repeats_the_server_message():
    error = MCPError(-32603, "could not find ticket for alice@example.com")
    kind = _error_kind(error, StatusLog())
    assert "alice" not in kind
    assert kind == "MCPError, MCP error -32603"


def test_listed_tool_keeps_its_schema_but_drops_fastmcp_markers():
    wrapped = {
        "type": "object",
        "properties": {"result": {"type": "array"}},
        "required": ["result"],
        "x-fastmcp-wrap-result": True,
    }
    snap = ToolSnap(
        uuid.uuid4(),
        "tickets",
        "search_tickets",
        "tickets_search_tickets",
        "ok",
        definition={"description": "Find tickets.", "outputSchema": wrapped},
    )
    listed = GatewayTool.build(None, snap, None).to_mcp_tool()
    assert listed.meta is None
    assert listed.output_schema == {k: v for k, v in wrapped.items() if not k.startswith("x-")}
    # FastMCP passes its own wrapper for older clients as an override; it is cleaned too.
    again = GatewayTool.build(None, snap, None).to_mcp_tool(outputSchema=wrapped)
    assert "x-fastmcp-wrap-result" not in again.output_schema


def test_capabilities_keep_tools_only():
    caps = mcp_types.ServerCapabilities(
        tools=mcp_types.ToolsCapability(list_changed=True),
        prompts=mcp_types.PromptsCapability(list_changed=True),
        resources=mcp_types.ResourcesCapability(subscribe=True, list_changed=True),
        logging=mcp_types.LoggingCapability(),
        completions=mcp_types.CompletionsCapability(),
        extensions={"io.modelcontextprotocol/ui": {}},
    )
    assert honest(caps).model_dump(exclude_none=True, by_alias=True) == {
        "tools": {"listChanged": True}
    }
