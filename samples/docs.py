"""A sample documentation MCP server that wants a fixed API key in ``X-Api-Key``.

This is the "fixed key" case from the ADR: the simplest sign-in, sent as it is.
"""

from __future__ import annotations

import os
import secrets

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from fastmcp.server.middleware import Middleware
from mcp.types import ToolAnnotations

API_KEY = os.environ["SAMPLE_DOCS_KEY"]  # required: no default key
PAGES = {
    "vpn": "To connect to the VPN, open the client and choose the nearest region.",
    "printers": "Printers are on every floor. If one catches fire, call facilities.",
    "laptops": "New laptops are ordered through the service desk.",
}


class RequireKey(Middleware):
    """Refuse every request without the right ``X-Api-Key`` header."""

    async def on_request(self, context, call_next):
        """Check the key before anything else."""
        given = get_http_headers(include_all=True).get("x-api-key", "")
        if not secrets.compare_digest(given, API_KEY):
            raise ToolError("invalid API key")
        return await call_next(context)


mcp = FastMCP("docs", version="1.0.0", middleware=[RequireKey()])


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def search_docs(text: str) -> list[str]:
    """Find documentation pages that mention the text."""
    return [name for name, body in PAGES.items() if text.lower() in body.lower()]


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_page(name: str) -> str:
    """Read one documentation page."""
    return PAGES.get(name, f"No page called {name}")


if __name__ == "__main__":
    mcp.run(
        transport="http",
        host=os.environ.get("HOST", "0.0.0.0"),  # noqa: S104
        port=int(os.environ.get("PORT", "9002")),
        show_banner=False,
        log_level="warning",
    )
