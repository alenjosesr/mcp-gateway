"""Reused HTTP connections to server copies, for tool calls.

Why this exists: every call used to open a new connection to the server (TCP,
and TLS for HTTPS), used it for one MCP session and closed it. A busy server
paid that on every call. Here calls share a pool of open connections per
server copy, and each call still gets its own HTTP client with its own
headers, cookies and status log, and its own MCP session (ADR section 6).

What keeps this safe:

* A pool belongs to one server copy address (scheme, host, port and path, so
  two servers on one host never share a connection), one TLS setting (the
  certificate authority and the client certificate, ``tls.TLS``) and one set
  of addresses ``egress.check_url`` approved (or the company proxy). A
  connection opened for one of them is never used for another, so after the
  server's address, its DNS answer, its certificate authority or its client
  certificate changes, calls go through a new pool. A connection that
  presented one client certificate is never used for a server that expects
  another. The pool's transport is bound to that host and those addresses
  (``egress.PinnedTransport``), whatever a task checked.
* The shared part holds no headers and no cookies. Sign-in headers live on
  the per-call client, so they can't reach another server or another app.
* The MCP SDK closes the HTTP client it was given when the session ends. That
  closes the call's lease (``_Lease``), never the shared pool.
* An idle connection is kept for ``KEEPALIVE_S``, below the 5 s that common
  servers (uvicorn, Node) wait before closing it themselves, so we rarely send
  on a connection the server is closing. Pools nobody used for ``POOL_IDLE_S``,
  and pools another address or TLS setting replaced, are closed.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

import httpx2

from mcpgw.egress import PinnedTransport, approved_addresses, http_client
from mcpgw.tls import TLS

KEEPALIVE_S = 4.0
POOL_IDLE_S = 60.0
#: No cap on connections of our own: ``Limits.slot`` already caps calls in progress
#: per server copy.
_LIMITS = httpx2.Limits(
    max_connections=None, max_keepalive_connections=100, keepalive_expiry=KEEPALIVE_S
)


@dataclass(eq=False)
class _Pool:
    """Open connections to one copy address, with one TLS setting and approved IPs."""

    key: tuple
    transport: PinnedTransport
    leases: int = 0
    used: float = field(default_factory=time.monotonic)


class _Lease(httpx2.AsyncBaseTransport):
    """One call's use of a shared pool. Closing it gives the pool back and keeps it open."""

    def __init__(self, pool: _Pool) -> None:
        self.pool = pool
        self.open = True
        pool.leases += 1

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Send the request over one of the pool's connections."""
        if not self.open:
            raise RuntimeError("This call's connection lease is already closed")
        self.pool.used = time.monotonic()
        return await self.pool.transport.handle_async_request(request)

    async def aclose(self) -> None:
        """End this call's use of the pool. The pool and its connections stay open."""
        if self.open:
            self.open = False
            self.pool.leases -= 1
            self.pool.used = time.monotonic()


class Pools:
    """The shared pools of one process, by copy address, TLS setting and IPs."""

    def __init__(self) -> None:
        self.pools: dict[tuple, _Pool] = {}
        self._closing: set[asyncio.Task] = set()

    @staticmethod
    def key(url: str, tls: TLS | None) -> tuple | None:
        """The pool a call to ``url`` uses, or ``None`` when ``check_url`` didn't approve it.

        ``tls`` is part of it whole: authority, certificate and key.
        """
        parsed = httpx2.URL(url)
        addresses = approved_addresses(parsed.host.lower())
        if addresses is None:
            return None
        return ((parsed.scheme, parsed.host.lower(), parsed.port, parsed.path), tls, addresses)

    def client(self, url: str, tls: TLS | None, **kwargs) -> httpx2.AsyncClient:
        """An HTTP client for one call to ``url``, over a shared pool.

        ``check_url`` must have approved the URL's host in this task. If it
        didn't, the client gets its own connections, as before pools existed.
        """
        verify = tls.context() if tls else True
        key = self.key(url, tls)
        if key is None:
            return http_client(verify=verify, **kwargs)
        place, _, addresses = key
        self._sweep(place, key)
        pool = self.pools.get(key)
        if pool is None:
            transport = PinnedTransport(
                verify=verify,
                trust_env=False,
                limits=_LIMITS,
                host=place[1],
                addresses=addresses,
            )
            pool = self.pools[key] = _Pool(key, transport)
        return httpx2.AsyncClient(
            transport=_Lease(pool), follow_redirects=False, trust_env=False, **kwargs
        )

    def _sweep(self, place: tuple, keep: tuple) -> None:
        """Close unused pools that are idle, or that another address or TLS setting replaced."""
        now = time.monotonic()
        for key, pool in list(self.pools.items()):
            replaced = key[0] == place and key != keep
            if pool.leases == 0 and (replaced or now - pool.used > POOL_IDLE_S):
                del self.pools[key]
                task = asyncio.get_running_loop().create_task(pool.transport.aclose())
                self._closing.add(task)
                task.add_done_callback(self._closing.discard)


#: The one set of pools in this process, used by ``upstream.proxy_client``.
POOLS = Pools()
