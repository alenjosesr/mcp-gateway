"""Open an MCP connection to a server copy, the same way for calls and health checks.

Why this exists: calls and checks must sign in, verify certificates and refuse
redirects identically. The proxy client used for calls also switches off what
FastMCP passes on by default (ADR sections 6 and 21): the app's HTTP headers,
the server using the app's model (sampling), reading the app's folders (roots),
and URL questions that would put an unapproved link in front of a person. Form
questions are passed on with the server's name in front.
"""

from __future__ import annotations

from typing import Any

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.dependencies import get_context
from fastmcp.server.providers.proxy import ProxyClient
from mcp.types import ElicitRequestFormParams, ElicitResult
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from mcpgw.connections import POOLS
from mcpgw.egress import make_http_client_factory

#: Values of ``server_copy.protocol``: "legacy" for the initialize handshake,
#: otherwise the modern protocol version the server spoke at the last check.
LEGACY = "legacy"


def protocol_mode(protocol: str | None) -> str:
    """The FastMCP ``mode`` for a stored protocol. Unknown means "find out"."""
    return protocol or "auto"


class StatusLog:
    """HTTP status codes the server answered during one connection.

    The MCP SDK turns an HTTP 401 into a generic ``MCPError(-32603, "Server
    returned an error response")``, so the status code is lost by the time an
    exception reaches us. This response hook keeps it, so the gateway can tell
    "the server refused our token" (renew and retry once) from other failures.
    """

    def __init__(self) -> None:
        self.codes: list[int] = []

    async def hook(self, response: httpx2.Response) -> None:
        """Record one response's status code."""
        self.codes.append(response.status_code)

    def refused(self) -> int | None:
        """401 or 403 if the server refused the sign-in during this connection."""
        return next((c for c in self.codes if c in (401, 403)), None)

    def error(self) -> int | None:
        """The first HTTP error status, if any."""
        return next((c for c in self.codes if c >= 400), None)


def _transport(
    url: str,
    headers: dict[str, str],
    ca_pem: str | None,
    timeout_s: float,
    status: StatusLog | None = None,
    pooled: bool = False,
) -> StreamableHttpTransport:
    if pooled:

        def factory(**kwargs) -> httpx2.AsyncClient:
            return POOLS.client(url, ca_pem, **kwargs)

    else:
        factory = make_http_client_factory(ca_pem)

    def with_timeout(headers=None, timeout=None, auth=None, **_ignored) -> httpx2.AsyncClient:
        # FastMCP asks for follow_redirects=True; we never follow them (ADR section 21),
        # because httpx strips only Authorization on a cross-origin redirect, not custom
        # key headers such as X-Api-Key.
        client = factory(
            headers=headers,
            auth=auth,
            timeout=httpx2.Timeout(min(timeout_s, 30.0), read=timeout_s + 5),
        )
        if status is not None:
            client.event_hooks.setdefault("response", []).append(status.hook)
        return client

    return StreamableHttpTransport(url, headers=headers, httpx_client_factory=with_timeout)


def _named_elicitation(server_name: str):
    """Pass form questions on with the server's name in front; refuse everything else."""

    async def handler(message: str, response_type: type, params: Any, context: Any) -> ElicitResult:
        if not isinstance(params, ElicitRequestFormParams):
            return ElicitResult(action="decline")
        ctx = get_context()
        result = await ctx.session.elicit(
            message=f"[{server_name}] {message}",
            requested_schema=params.requested_schema,
            related_request_id=ctx.request_id,
        )
        return ElicitResult(action=result.action, content=result.content)

    return handler


def proxy_client(
    url: str,
    headers: dict[str, str],
    *,
    server_name: str,
    protocol: str | None,
    ca_pem: str | None,
    timeout_s: float,
    status: StatusLog | None = None,
) -> ProxyClient:
    """A client for one call on behalf of an app. Never shared between apps or calls.

    Its HTTP connections come from a shared pool (``connections.POOLS``); its
    headers, cookies, status log and MCP session are its own.
    """
    return ProxyClient(
        _transport(url, headers, ca_pem, timeout_s, status, pooled=True),
        forward_incoming_headers=False,
        mode=protocol_mode(protocol),
        sampling_handler=None,
        roots=None,
        elicitation_handler=_named_elicitation(server_name),
        message_handler=None,  # the server's own "list changed" means nothing until approved
        # Server log messages are not passed on: FastMCP would forward their text
        # to the app before we could mask a credential in it.
        log_handler=_drop_log,
        timeout=timeout_s,
    )


async def _drop_log(message: Any) -> None:
    """Ignore a server's log message (see ``proxy_client``)."""
    del message


def check_client(
    url: str,
    headers: dict[str, str],
    *,
    ca_pem: str | None,
    timeout_s: float = 15.0,
    status: StatusLog | None = None,
) -> Client:
    """A client for health checks and tool listing: finds out which protocol the server speaks."""
    return Client(
        _transport(url, headers, ca_pem, timeout_s, status), mode="auto", timeout=timeout_s
    )


def negotiated_protocol(client: Client) -> str:
    """``legacy`` or the modern version string, to pin calls to what the server speaks."""
    version = client.protocol_version
    return version if version in MODERN_PROTOCOL_VERSIONS else LEGACY
