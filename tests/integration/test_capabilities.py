"""What an app is told the gateway can do, and what its tool list looks like.

The gateway serves tools only. It must not advertise prompts, resources,
logging or the UI extension on either protocol era, its tool list carries no
FastMCP-only markers, and results that aren't objects still come back as
structured content. The Claude Code project file never holds the key.
"""

from __future__ import annotations

import json

import httpx2
import pytest
from fastmcp import Client

pytestmark = pytest.mark.asyncio(loop_scope="session")

MODERN = "2026-07-28"
LEGACY = "2025-11-25"


@pytest.fixture(scope="module")
def key(stack):
    return stack.add_app(
        "honest",
        [
            {"server": "tickets", "tools": "all-approved"},
            {"server": "docs", "tools": "all-approved"},
        ],
    )


def rpc(url: str, key: str, method: str, params: dict, version: str) -> dict:
    """One JSON-RPC request as a plain client sends it; returns the raw ``result``."""
    headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": version,
    }
    if version == MODERN:
        headers["Mcp-Method"] = method
        if method == "tools/call":
            headers["Mcp-Name"] = params["name"]
        params = {
            **params,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": version,
                "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
                "io.modelcontextprotocol/clientCapabilities": {},
            },
        }
    r = httpx2.post(
        f"{url}/",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    )
    text = r.text
    if "data:" in text:
        text = [line[5:] for line in text.splitlines() if line.startswith("data:")][-1]
    body = json.loads(text)
    assert "result" in body, body
    return body["result"]


def capabilities(url: str, key: str, version: str) -> dict:
    if version == LEGACY:
        params = {
            "protocolVersion": LEGACY,
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        }
        return rpc(url, key, "initialize", params, LEGACY)["capabilities"]
    return rpc(url, key, "server/discover", {}, MODERN)["capabilities"]


@pytest.mark.parametrize("version", [LEGACY, MODERN])
async def test_only_tools_are_advertised(stack, key, version):
    caps = capabilities(stack.mcp(1), key, version)
    assert set(caps) == {"tools"}, caps
    assert "extensions" not in caps  # no io.modelcontextprotocol/ui
    # Only the 2026 listen stream can carry list_changed; without sessions the
    # older protocol has no stream for it (the GET stream answers 405).
    assert caps["tools"].get("listChanged", False) is (version == MODERN), caps


@pytest.mark.parametrize("version", [LEGACY, MODERN])
async def test_tool_list_has_no_fastmcp_markers(stack, key, version):
    tools = {t["name"]: t for t in rpc(stack.mcp(0), key, "tools/list", {}, version)["tools"]}
    assert "tickets_search_tickets" in tools and "docs_get_page" in tools
    text = json.dumps(tools)
    assert "fastmcp" not in text, text
    # A list result is still described as {"result": [...]}, which is what calls return.
    schema = tools["tickets_search_tickets"]["outputSchema"]
    assert schema["type"] == "object" and schema["required"] == ["result"]
    assert schema["properties"]["result"]["type"] == "array"
    assert tools["tickets_get_ticket"]["outputSchema"]["type"] == "object"


@pytest.mark.parametrize("version", [LEGACY, MODERN])
@pytest.mark.parametrize(
    ("tool", "args", "check"),
    [
        ("tickets_get_ticket", {"number": 1}, lambda s: s["title"] == "Printer on fire"),
        (
            "tickets_search_tickets",
            {"text": "VPN"},
            lambda s: [t["number"] for t in s["result"]] == [2],
        ),
        ("docs_get_page", {"name": "nothing"}, lambda s: s == {"result": "No page called nothing"}),
    ],
    ids=["object", "list", "text"],
)
async def test_structured_results_still_arrive(stack, key, version, tool, args, check):
    """Objects come as they are; lists and text inside ``{"result": ...}``, on both eras."""
    result = rpc(stack.mcp(0), key, "tools/call", {"name": tool, "arguments": args}, version)
    assert not result.get("isError"), result
    assert check(result["structuredContent"]), result


@pytest.mark.parametrize("mode", [MODERN, "legacy"])
async def test_fastmcp_clients_still_unwrap_results(stack, key, mode):
    async with Client(stack.mcp(1), auth=key, mode=mode) as c:
        found = await c.call_tool("tickets_search_tickets", {"text": "VPN"})
        page = await c.call_tool("docs_get_page", {"name": "nothing"})
        ticket = await c.call_tool("tickets_get_ticket", {"number": 1})
    assert [t["number"] for t in found.data] == [2]
    assert page.data == "No page called nothing"
    assert ticket.data["title"] == "Printer on fire"


async def test_claude_code_project_file_reads_the_key_from_the_environment(stack):
    r = stack.api("POST", "/api/apps", json={"name": "project-app", "rules": []})
    assert r.status_code == 201, r.text
    created = r.json()
    project = created["connect"]["claude_code_project"]
    assert created["key"] not in project and "mgw_" not in project
    server = json.loads(project)["mcpServers"]["gateway"]
    assert server == {
        "type": "http",
        "url": f"{stack.url(0)}/mcp",
        "headers": {"Authorization": "Bearer ${MCPGW_KEY}"},
    }
    # The command for one person still carries the key, as before.
    assert created["key"] in created["connect"]["claude_code"]
    detail = stack.api("GET", "/api/apps/project-app").json()
    assert detail["connect"]["claude_code_project"] == project
