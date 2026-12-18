"""Tell apps only what the gateway really serves.

Why this exists: FastMCP advertises prompts, resources (with ``subscribe``),
logging and the ``io.modelcontextprotocol/ui`` extension on every server,
because it has handlers for them. The gateway serves none of them: it passes
on tools only, and drops servers' log messages on purpose (``upstream.py``).
An app that believes the capabilities asks for prompts and resources that are
always empty, and a client like Claude Code shows them as features the
gateway doesn't have. This middleware rewrites the answer to ``initialize``
(older protocol) and ``server/discover`` (2026-07-28) through FastMCP's
documented ``on_initialize`` and ``on_discover`` hooks, so both eras say the
same thing.

``tools.listChanged`` is only true where a notification can reach the app.
The gateway runs without sessions (``stateless_http``), so on the older
protocol there is no stream to send it on: the GET stream answers 405. Apps
on 2026-07-28 get it on their listen stream.
"""

from __future__ import annotations

from typing import Any

import mcp_types
from fastmcp.server.middleware import Middleware

#: Capabilities the gateway has no use for until passthrough exists.
NOT_SERVED = ("prompts", "resources", "completions", "logging")


def honest(capabilities: mcp_types.ServerCapabilities) -> mcp_types.ServerCapabilities:
    """The same capabilities without the ones the gateway doesn't serve, and no extensions."""
    return capabilities.model_copy(update=dict.fromkeys((*NOT_SERVED, "extensions")))


class HonestCapabilities(Middleware):
    """Removes prompts, resources, logging and extensions from the capabilities apps see."""

    async def on_initialize(self, context, call_next):
        """Older protocol: the capabilities come in the ``initialize`` result.

        No ``listChanged`` here: without sessions there is nothing to send it on.
        """
        result = await call_next(context)
        if isinstance(result, mcp_types.InitializeResult):
            capabilities = honest(result.capabilities)
            if capabilities.tools is not None:
                tools = capabilities.tools.model_copy(update={"list_changed": False})
                capabilities = capabilities.model_copy(update={"tools": tools})
            result = result.model_copy(update={"capabilities": capabilities})
        return result

    async def on_discover(self, context, call_next) -> Any:
        """2026-07-28: the capabilities come in the ``server/discover`` result."""
        result = await call_next(context)
        if isinstance(result, mcp_types.DiscoverResult):
            result = result.model_copy(update={"capabilities": honest(result.capabilities)})
        return result
