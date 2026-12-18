"""One address per server: ``/mcp/{server}`` next to ``/mcp``.

Why this exists: an app that needs one server can connect to just that server.
Claude Code then shows its tools as ``mcp__tickets__get_ticket`` instead of
``mcp__gateway__tickets_get_ticket``, and the model's list holds only them.

The address only narrows: it is the same FastMCP server, the same app key and
the same rule check, with one more filter, "tools of this server". ``Entry``
(app.py) maps ``/mcp/{server}`` to ``/mcp/`` and leaves the server's name in
the ASGI scope, where nothing an app sends can set it. A server that doesn't
exist and one the app may not use look the same: an empty tool list and
"Unknown tool", as on ``/mcp``.

Tool names there drop the ``{server}_`` prefix. Every exposed name starts with
it (``names.name_problem``), so the short name maps back to exactly one entry
of the snapshot, and rules and the call log keep using the same identity.
"""

from __future__ import annotations

import re

from fastmcp.server.dependencies import get_http_request

#: The ASGI scope key that holds the server named in the address.
SCOPE_KEY = "mcpgw.server"
_PATH = re.compile(r"^/mcp/([a-z0-9]+(?:-[a-z0-9]+)*)/?$")


def server_in_path(path: str) -> str | None:
    """``/mcp/tickets`` → ``tickets``; ``None`` for ``/mcp`` and anything else."""
    match = _PATH.match(path)
    return match.group(1) if match else None


def current_server() -> str | None:
    """The server this request's address names, or ``None`` on ``/mcp``."""
    try:
        return get_http_request().scope.get(SCOPE_KEY)
    except RuntimeError:
        return None


def short_name(server: str, exposed: str) -> str | None:
    """``tickets_get_ticket`` → ``get_ticket`` for the server ``tickets``."""
    prefix = f"{server}_"
    if exposed.startswith(prefix) and len(exposed) > len(prefix):
        return exposed[len(prefix) :]
    return None


def exposed_name(name: str) -> str:
    """The name the snapshot knows, for a name an app sent on this address."""
    server = current_server()
    return f"{server}_{name}" if server else name
