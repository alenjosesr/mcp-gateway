"""Open an MCP connection to a server copy, the same way for calls and health checks.

Why this exists: calls and checks must sign in, verify certificates and refuse
redirects identically. The proxy client used for calls also switches off what
FastMCP passes on by default (ADR sections 6 and 21): the app's HTTP headers,
the server using the app's model (sampling), reading the app's folders (roots),
and URL questions that would put an unapproved link in front of a person. Form
questions are passed on with the server's name in front, unless they contain
one of the call's credentials. Server log messages are dropped, and progress goes on as
numbers only, without its text. A call's answer is
counted while it is read and cut off past ``MCPGW_MAX_RESULT_BYTES``.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import ssl
from collections.abc import Sequence
from typing import Any

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.dependencies import get_context
from fastmcp.server.providers.proxy import ProxyClient
from mcp.types import ElicitRequestFormParams, ElicitResult
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from mcpgw.connections import POOLS
from mcpgw.egress import approved_addresses, make_http_client_factory
from mcpgw.redact import Redactor
from mcpgw.tls import TLS

#: Values of ``server_copy.protocol``: "legacy" for the initialize handshake,
#: otherwise the modern protocol version the server spoke at the last check.
LEGACY = "legacy"
log = logging.getLogger("mcpgw.upstream")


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


#: TLS alerts a server sends when it wants a client certificate and got none,
#: or doesn't accept the one we sent (mTLS). Our own refusal of the server's
#: certificate is ``CERTIFICATE_VERIFY_FAILED``, not an alert, so it isn't here.
_CERTIFICATE_ALERTS = (
    "ALERT_CERTIFICATE_REQUIRED",
    "ALERT_BAD_CERTIFICATE",
    "ALERT_UNKNOWN_CA",
    "ALERT_CERTIFICATE_UNKNOWN",
    "ALERT_CERTIFICATE_EXPIRED",
    "ALERT_CERTIFICATE_REVOKED",
    "ALERT_UNSUPPORTED_CERTIFICATE",
    "ALERT_ACCESS_DENIED",
)
#: How long ``diagnose_certificate`` waits for a server to refuse us.
DIAGNOSE_S = 2.0
CLOSED_AFTER_HANDSHAKE = (
    "The server closed the connection right after the TLS handshake: it wants a "
    "client certificate, or doesn't accept this one"
)


def _alert(error: BaseException) -> str | None:
    reason = getattr(error, "reason", None)
    text = f"{reason if isinstance(reason, str) else ''} {error}".upper()
    for alert in _CERTIFICATE_ALERTS:
        if alert in text:
            return alert.removeprefix("ALERT_").replace("_", " ").lower()
    return None


def certificate_refused(error: BaseException) -> str | None:
    """The TLS alert, in words, if the server refused our client certificate; else ``None``."""
    seen: set[int] = set()
    stack = [error]
    while stack:
        e = stack.pop()
        if id(e) in seen:
            continue
        seen.add(id(e))
        if alert := _alert(e):
            return alert
        if isinstance(e, BaseExceptionGroup):
            stack.extend(e.exceptions)
        stack.extend(x for x in (e.__cause__, e.__context__) if x is not None)
    return None


async def diagnose_certificate(url: str, tls: TLS | None) -> str | None:
    """After a failed HTTPS check: does the server refuse our client certificate, or want one?

    Why: with TLS 1.3 a server checks the client certificate after the
    handshake. Many servers (uvicorn among them) then close without an alert
    we can read, and the request we were writing fails as a broken pipe, which
    looks like any dropped connection. So this connects once more, to an
    address the egress check approved in this task, finishes the handshake,
    sends nothing and listens briefly: a server that accepts us waits for a
    request; one that refuses us sends an alert or closes at once. Hosts
    behind the company proxy aren't diagnosed.
    """
    parsed = httpx2.URL(url)
    addresses = approved_addresses(parsed.host)
    if parsed.scheme != "https" or not isinstance(addresses, tuple) or not addresses:
        return None
    context = tls.context() if tls else True
    if context is True:
        context = ssl.create_default_context()
    address = addresses[0].split("%")[0]
    return await asyncio.to_thread(_listen, address, parsed.port or 443, parsed.host, context)


def _listen(address: str, port: int, host: str, context: ssl.SSLContext) -> str | None:
    try:
        with (
            socket.create_connection((address, port), timeout=DIAGNOSE_S) as raw,
            context.wrap_socket(raw, server_hostname=host) as connection,
        ):
            # The handshake finished. A server that accepts us now waits for a request.
            try:
                data = connection.recv(1)
            except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
                return CLOSED_AFTER_HANDSHAKE
    except ssl.SSLError as error:
        # A closed connection *during* the handshake (a reset, an overloaded
        # server) says nothing about our certificate; only a named alert does.
        alert = _alert(error)
        return f"The server refused the client certificate ({alert})" if alert else None
    except OSError:  # a time-out included: the server is waiting for a request
        return None
    return None if data else CLOSED_AFTER_HANDSHAKE


class TooLarge(httpx2.StreamError):
    """A server's answer passed the gateway's size limit, or was compressed; reading stopped.

    A ``StreamError``, because the MCP SDK turns that into a clean error reply
    for the request instead of failing the whole connection.
    """


#: Encodings httpx can unpack (some only with optional packages installed).
#: A superset on purpose: refusing one httpx can't unpack costs nothing.
_UNPACKED = frozenset({"gzip", "x-gzip", "deflate", "br", "zstd"})


class SizeLimit:
    """Counts the bytes of one call's HTTP answers and stops reading past a limit.

    Why: a server could answer with hundreds of megabytes, and the MCP SDK reads
    a JSON answer whole (and FastMCP and our masking copy it again). This
    response hook wraps each answer's byte stream, so reading stops as soon as
    the call's answers together pass the limit, and the rest is never buffered.

    Calls ask for answers without compression. A compressed answer is refused
    when its body is read, before any byte of it is: the bytes we count would
    be the packed ones, and 1 MB of gzip can unpack to 1 GB inside httpx, after
    our count. Only encodings httpx could unpack are refused; httpx passes any
    other ``Content-Encoding`` (say a wrong ``utf-8``) through as it is, so
    those bodies are counted like plain ones. A body that is never read, or
    brings no bytes, is fine: nothing gets unpacked.

    The SDK hides the reason behind a generic error, so ``exceeded`` and
    ``bad_encoding`` tell the gateway what happened (like ``StatusLog`` does
    for status codes).
    """

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self.read = 0
        self.exceeded = False
        #: The ``Content-Encoding`` of a refused compressed answer.
        self.bad_encoding: str | None = None

    async def hook(self, response: httpx2.Response) -> None:
        """Wrap one response's body so every byte read is counted, or refuse it if compressed."""
        values = response.headers.get_list("content-encoding", split_commas=True)
        encodings = [v.strip().lower() for v in values if v.strip().lower() not in ("", "identity")]
        if _UNPACKED.intersection(encodings):
            response.stream = _RefusedStream(response.stream, self, ", ".join(encodings))
        else:
            response.stream = _CountedStream(response.stream, self)

    def count(self, size: int) -> None:
        """Add ``size`` bytes; raise ``TooLarge`` once the total passes the limit."""
        self.read += size
        if self.read > self.max_bytes:
            self.exceeded = True
            raise TooLarge(f"the answer is larger than {self.max_bytes} bytes")


class _CountedStream(httpx2.AsyncByteStream):
    """A response body that reports each chunk to a ``SizeLimit`` before passing it on."""

    def __init__(self, inner, limit: SizeLimit) -> None:
        self.inner = inner
        self.limit = limit

    async def __aiter__(self):
        async for chunk in self.inner:
            self.limit.count(len(chunk))
            yield chunk

    async def aclose(self) -> None:
        await self.inner.aclose()


class _RefusedStream(httpx2.AsyncByteStream):
    """The body of a compressed answer: the first byte that arrives is refused.

    Only bytes that arrive count as a refusal. A compressed answer whose body
    nobody reads (say a 202 to a notification), or that turns out empty (a
    session DELETE), unpacks nothing and harms no one. Headers can't decide
    that: ``Content-Length: 0`` next to ``Transfer-Encoding: chunked`` still
    brings a body.
    """

    def __init__(self, inner, limit: SizeLimit, encoding: str) -> None:
        self.inner = inner
        self.limit = limit
        self.encoding = encoding

    async def __aiter__(self):
        async for chunk in self.inner:
            if chunk:
                self.limit.bad_encoding = self.encoding
                raise TooLarge(
                    f"the answer is compressed ({self.encoding}); the gateway refuses that"
                )
        return
        yield b""  # pragma: no cover - makes this an async generator

    async def aclose(self) -> None:
        await self.inner.aclose()


def _transport(
    url: str,
    headers: dict[str, str],
    tls: TLS | None,
    timeout_s: float,
    status: StatusLog | None = None,
    size_limit: SizeLimit | None = None,
    pooled: bool = False,
) -> StreamableHttpTransport:
    if pooled:

        def factory(**kwargs) -> httpx2.AsyncClient:
            return POOLS.client(url, tls, **kwargs)

    else:
        factory = make_http_client_factory(tls)

    def with_timeout(headers=None, timeout=None, auth=None, **_ignored) -> httpx2.AsyncClient:
        # FastMCP asks for follow_redirects=True; we never follow them (ADR section 21),
        # because httpx strips only Authorization on a cross-origin redirect, not custom
        # key headers such as X-Api-Key.
        client = factory(
            headers=headers,
            auth=auth,
            timeout=httpx2.Timeout(min(timeout_s, 30.0), read=timeout_s + 5),
        )
        hooks = client.event_hooks.setdefault("response", [])
        if status is not None:
            hooks.append(status.hook)
        if size_limit is not None:
            hooks.append(size_limit.hook)
        return client

    extra: dict[str, Any] = {}
    if size_limit is not None:
        # Compressed answers are refused (see SizeLimit), so ask for none.
        headers = {**headers, "Accept-Encoding": "identity"}
        # The SDK caps one streamed event at 1 MiB by itself; our limit replaces that.
        extra["max_sse_event_size"] = size_limit.max_bytes
    return StreamableHttpTransport(url, headers=headers, httpx_client_factory=with_timeout, **extra)


def _named_elicitation(server_name: str, secrets: Sequence[str] = ()):
    """Pass form questions on with the server's name in front; decline everything else.

    A question that contains one of the call's secrets anywhere, in its message
    or its schema (property names included), is declined and never reaches the
    app, as on the newest protocol (``GatewayTool._screen_asks``). Masking
    can't cover a property name: the answer is keyed by it.
    """
    redactor = Redactor(secrets)

    async def handler(message: str, response_type: type, params: Any, context: Any) -> ElicitResult:
        if not isinstance(params, ElicitRequestFormParams):
            return ElicitResult(action="decline")
        if redactor.contains([message, params.requested_schema]):
            log.warning(
                "%s asked the app a question that contains its credential; declined", server_name
            )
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
    tls: TLS | None,
    timeout_s: float,
    status: StatusLog | None = None,
    size_limit: SizeLimit | None = None,
    secrets: Sequence[str] = (),
) -> ProxyClient:
    """A client for one call on behalf of an app. Never shared between apps or calls.

    Its HTTP connections come from a shared pool (``connections.POOLS``); its
    headers, cookies, status log and MCP session are its own. ``secrets`` are
    the call's credentials, masked in questions passed on to the app.
    """
    return ProxyClient(
        _transport(url, headers, tls, timeout_s, status, size_limit, pooled=True),
        forward_incoming_headers=False,
        mode=protocol_mode(protocol),
        sampling_handler=None,
        roots=None,
        elicitation_handler=_named_elicitation(server_name, secrets),
        message_handler=None,  # the server's own "list changed" means nothing until approved
        # Server log messages are not passed on: FastMCP would forward their text
        # to the app before we could mask a credential in it.
        log_handler=_drop_log,
        # For the same reason, progress goes on as numbers only, without its text.
        progress_handler=_progress_numbers_only,
        timeout=timeout_s,
    )


async def _drop_log(message: Any) -> None:
    """Ignore a server's log message (see ``proxy_client``)."""
    del message


async def _progress_numbers_only(progress: float, total: float | None, message: str | None) -> None:
    """Pass a server's progress on to the app, but not its message (see ``proxy_client``).

    FastMCP's default handler forwards the message too, unmasked.
    """
    del message
    await get_context().report_progress(progress, total)


def check_client(
    url: str,
    headers: dict[str, str],
    *,
    tls: TLS | None,
    timeout_s: float = 15.0,
    status: StatusLog | None = None,
) -> Client:
    """A client for health checks and tool listing: finds out which protocol the server speaks."""
    return Client(_transport(url, headers, tls, timeout_s, status), mode="auto", timeout=timeout_s)


def negotiated_protocol(client: Client) -> str:
    """``legacy`` or the modern version string, to pin calls to what the server speaks."""
    version = client.protocol_version
    return version if version in MODERN_PROTOCOL_VERSIONS else LEGACY
