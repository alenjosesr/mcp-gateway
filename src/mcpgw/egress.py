"""Where the gateway may connect: allowed hosts, address checks, and our HTTP client.

Why this exists: a gateway holds everyone's secrets and can be talked into
calling an internal address (ADR section 21). So it talks only to allowed hosts.
A *public* host must resolve to public addresses, checked right before
connecting. Cloud metadata and link-local addresses are always blocked, except
this computer's own address in the local setup. HTTPS is required unless an
admin accepts HTTP for that host. Redirects are never followed.

The address we check is the address we connect to: ``check_url`` remembers the
addresses it approved (in a context variable, so only the request that checked
them sees them), and our HTTP clients connect to one of those instead of asking
DNS again. Otherwise a DNS server could answer with a safe address for the
check and with an internal one a moment later for the connection.

Approved DNS answers are kept for ``DNS_CACHE_S``, so busy servers don't
cost a lookup on every call. Every check still applies the current rules to
the answer it uses, an answer that fails is dropped, and the request connects
to exactly the addresses that check approved. Tool calls reuse connections
through ``mcpgw.connections``, whose pools are bound to those addresses.

**The company proxy** (``MCPGW_PROXY``, release 2) carries requests to hosts
marked *public*, and only those; internal hosts are always reached directly.
For a proxied host the gateway can't pin an address: the proxy looks up the
name and connects, and in many networks the gateway can't even resolve public
names. So for those hosts ``check_url`` applies every host rule (allowed
host, HTTPS, an address in the URL must be public, no addresses in disguise),
and, when our DNS knows the name, refuses it if any address it gets is
private, loopback, link-local or metadata. Then it leaves the connection to
the proxy, as ADR section 21 says: "Public hosts behind a company proxy are
checked by that proxy instead." The cost: the proxy may resolve the name
differently from us (or we can't resolve it at all), so **the proxy itself
must block metadata and internal ranges**. Internal hosts keep the full
check and the pinning, and never reach the proxy.
"""

from __future__ import annotations

import asyncio
import contextvars
import ipaddress
import re
import socket
import string
import time
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit, urlunsplit

import httpx2
from fastmcp.server.auth.ssrf import is_ip_allowed

from mcpgw.tls import TLS

#: Names Podman and Docker give "this computer" inside a container.
LOCAL_HOST_NAMES = {"host.containers.internal", "host.docker.internal"}
#: Cloud metadata services outside link-local space: AWS IPv6, GCP IPv6 and
#: Alibaba Cloud. (169.254.169.254 is link-local anyway; listed for clarity.)
_METADATA = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("fd00:ec2::254"),
    ipaddress.ip_address("fd20:ce::254"),
    ipaddress.ip_address("100.100.100.200"),
}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")


@dataclass(frozen=True)
class ViaProxy:
    """``check_url``'s answer for a public host reached through the company proxy.

    There is no address to pin: the proxy resolves the name (see the module text).
    """

    proxy: str


#: Addresses ``check_url`` approved, per host name, for the requests that follow
#: it in the same task (and the tasks it starts). Never changed in place.
_PINNED: contextvars.ContextVar[Mapping[str, tuple[str, ...] | ViaProxy]] = contextvars.ContextVar(
    "mcpgw_pinned", default=MappingProxyType({})
)
#: ``MCPGW_PROXY``, set once at start (``use_proxy``).
_PROXY: str | None = None


#: How long an approved DNS answer is reused. Short, so a server that moves is
#: followed soon; long enough that busy servers don't ask DNS on every call.
DNS_CACHE_S = 30.0
#: (host, port) -> (expires, addresses). Only answers ``check_url`` approved,
#: never empty: these are the addresses direct calls connect to.
_DNS: dict[tuple[str, int], tuple[float, tuple[str, ...]]] = {}
#: The same for public hosts behind the proxy, where an answer may be empty
#: (our DNS doesn't know the name). Kept apart so it never reaches a direct call.
_PROXIED_DNS: dict[tuple[str, int], tuple[float, tuple[str, ...]]] = {}


class EgressDenied(Exception):
    """The gateway refused to connect. The message says why and how to fix it."""


@dataclass(frozen=True)
class HostRule:
    """One allowed host, as held in the snapshot."""

    host: str
    kind: str  # public or internal
    allow_http: bool


def host_of(url: str) -> str:
    """The lowercase host name of a URL, without port."""
    return (urlsplit(url).hostname or "").lower()


_DEFAULT_PORT = {"http": 80, "https": 443}


def normalise_url(url: str) -> str:
    """One spelling per address, to tell whether two addresses name the same server.

    Lowercase scheme and host, no trailing dot on the host, no default port,
    escapes of unreserved characters decoded (``%6D`` is ``m``) and the others
    in lowercase, dot segments removed (``/a/../mcp`` is ``/mcp``, RFC 3986
    section 5.2.4), ``//`` collapsed, no trailing ``/``, and no query or
    fragment: ``/mcp?team=b`` is the same server as ``/mcp``. Store the
    address as it was given; compare this. Raises ``ValueError`` for an
    address with a user name or password in it (``https://user:pw@host``):
    those belong in a sign-in, and ``@`` is a classic way to hide the real host.
    """
    parts = urlsplit(url.strip())
    if "@" in parts.netloc:
        raise ValueError("an address can't hold a user name or password; use a sign-in for that")
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").rstrip(".")
    port = parts.port  # a port that isn't a number raises ValueError
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != _DEFAULT_PORT.get(scheme):
        netloc += f":{port}"
    # Escapes first, so %2E%2E is a dot segment too; empty segments are "//".
    path = _ESCAPE.sub(_unescape_unreserved, parts.path)
    segments: list[str] = []
    for segment in path.split("/"):
        if segment == "..":
            if segments:
                segments.pop()
        elif segment not in ("", "."):
            segments.append(segment)
    return urlunsplit((scheme, netloc, "/" + "/".join(segments) if segments else "", "", ""))


_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")


def _unescape_unreserved(match: re.Match) -> str:
    char = chr(int(match.group(1), 16))
    return char if char in _UNRESERVED else match.group(0).lower()


def address_in_disguise(host: str) -> bool:
    """True for an IP address, plain or disguised: ``2130706433``, ``0x7f.1``, ``0177.0.0.1``."""
    host = host.strip("[]")
    return _ip_literal(host) or all(
        _NUMERIC_LABEL.fullmatch(label) for label in host.rstrip(".").split(".")
    )


async def _resolve(host: str, port: int) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise EgressDenied(f"can't find the address of {host}: {error.strerror}") from None
    # Keep the system's order of preference; connections try them in this order.
    return list(dict.fromkeys(info[4][0] for info in infos))


def embedded_ipv4(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> set:
    """The address itself, plus any IPv4 address hidden inside an IPv6 one.

    Why: ``::ffff:169.254.169.254`` (IPv4-mapped) or ``64:ff9b::a9fe:a9fe``
    (NAT64) reach the IPv4 address on many networks, but ``is_link_local`` and
    a plain set lookup don't see it. FastMCP has a fuller version, but it is a
    private name (``_embedded_ipv4_addresses``), so we keep the common forms here.
    """
    found: set = {ip}
    if isinstance(ip, ipaddress.IPv6Address):
        low32 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        for v4 in (ip.ipv4_mapped, ip.sixtofour, *(ip.teredo or ())):
            if v4 is not None:
                found.add(v4)
        if ip in _NAT64 or (ip in _IPV4_COMPATIBLE and int(ip) > 1):
            found.add(low32)
    return found


def _always_blocked(ip) -> bool:
    return any(a.is_link_local or a in _METADATA for a in embedded_ipv4(ip))


def use_proxy(proxy: str | None) -> None:
    """Send requests to public hosts through ``proxy`` from now on (``MCPGW_PROXY``)."""
    global _PROXY
    _PROXY = proxy or None


def _ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


#: One label of an address in a form ``inet_aton`` accepts but ``ipaddress``
#: doesn't: decimal, hex (``0x7f``) or octal (``0177``).
_NUMERIC_LABEL = re.compile(r"(0x[0-9a-f]*|[0-9]+)")


async def _check_proxied(host: str, port: int, rule: HostRule, local_setup: bool) -> None:
    """The checks we can still make for a public host the proxy will reach.

    * An address in the URL is checked as it is.
    * A name made only of numbers (``2130706433``, ``0x7f.1``, ``0177.0.0.1``,
      ``127.1``) is an address in disguise: a proxy may read it as 127.0.0.1.
      It is refused.
    * If the gateway can resolve the name, every address must pass the same
      rules as a direct call (public, never metadata or link-local). If it
      can't, the proxy may be the only resolver, so we carry on: from there
      the proxy's own rules must block metadata and internal ranges.

    Answers, and failed lookups, are kept for ``DNS_CACHE_S`` in a cache of
    their own (``_PROXIED_DNS``), so a network without public DNS doesn't wait
    for a failed lookup on every call. Never in ``_DNS``: an empty answer
    there could later look approved to a direct call.
    """
    if _ip_literal(host):
        _approve(host, rule, [host], local_setup)
        return
    if address_in_disguise(host):
        raise EgressDenied(f"{host} looks like an address in an unusual form; write it plainly")
    cached = _PROXIED_DNS.get((host, port))
    if cached is not None and cached[0] > time.monotonic():
        addresses = list(cached[1])
    else:
        try:
            addresses = await _resolve(host, port)
        except EgressDenied:
            addresses = []  # not in our DNS: the proxy resolves it
        _PROXIED_DNS[(host, port)] = (time.monotonic() + DNS_CACHE_S, tuple(addresses))
    try:
        _approve(host, rule, addresses, local_setup)
    except EgressDenied:
        _PROXIED_DNS.pop((host, port), None)
        raise


async def check_url(url: str, hosts: dict[str, HostRule], *, local_setup: bool) -> None:
    """Raise ``EgressDenied`` unless the gateway may connect to ``url`` right now."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    rule = hosts.get(host)
    if rule is None:
        raise EgressDenied(f"{host} is not an allowed host. An admin can add it under Settings.")
    if parts.scheme == "http" and not rule.allow_http:
        raise EgressDenied(f"{host} must use HTTPS, or an admin must accept HTTP for it.")
    if parts.scheme not in ("http", "https"):
        raise EgressDenied(f"{parts.scheme}:// addresses are not supported")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if _PROXY and rule.kind == "public":
        await _check_proxied(host, port, rule, local_setup)
        _PINNED.set({**_PINNED.get(), host: ViaProxy(_PROXY)})
        return
    cached = _DNS.get((host, port))
    hit = cached is not None and cached[0] > time.monotonic()
    addresses = list(cached[1]) if hit else await _resolve(host, port)
    try:
        if not addresses:
            raise EgressDenied(f"can't find the address of {host}")
        _approve(host, rule, addresses, local_setup)
    except EgressDenied:
        _DNS.pop((host, port), None)
        raise
    if not hit:
        _DNS[(host, port)] = (time.monotonic() + DNS_CACHE_S, tuple(addresses))
    _PINNED.set({**_PINNED.get(), host: tuple(addresses)})


def _approve(host: str, rule: HostRule, addresses: list[str], local_setup: bool) -> None:
    """Raise ``EgressDenied`` unless every address is one the rule lets us connect to."""
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        own_machine = local_setup and host in LOCAL_HOST_NAMES
        if _always_blocked(ip) and not own_machine:
            raise EgressDenied(f"{host} resolves to {ip}, a link-local or cloud metadata address")
        if rule.kind == "public" and not is_ip_allowed(str(ip)):
            raise EgressDenied(
                f"{host} is marked public but resolves to the private address {ip}. "
                "Mark it internal if that is expected."
            )


def approved_addresses(host: str) -> tuple[str, ...] | ViaProxy | None:
    """The addresses ``check_url`` approved for ``host`` in this task, if it checked it.

    ``ViaProxy`` for a public host that goes through the company proxy.
    """
    return _PINNED.get().get(host.lower())


def forget_address(url: str) -> None:
    """Ask DNS again on the next check of this URL's host, e.g. after a refused connection."""
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    _DNS.pop(((parts.hostname or "").lower(), port), None)


def forget_addresses() -> None:
    """Drop every remembered DNS answer (tests, and nothing else, need this)."""
    _DNS.clear()
    _PROXIED_DNS.clear()


class PinnedTransport(httpx2.AsyncHTTPTransport):
    """Connects to an address ``check_url`` approved, not to a fresh DNS answer.

    The URL's host name is swapped for the approved address just before
    connecting. The ``Host`` header was already set from the name, and the
    ``sni_hostname`` extension keeps TLS and the certificate check on the name.
    This is how FastMCP pins its own fetches (``fastmcp.server.auth.ssrf``).
    If an address refuses the connection, the next approved one is tried, like
    a normal connection would. Hosts that weren't checked in this task, and IP
    addresses, connect as usual. A checked host with no approved address is
    refused; it never falls back to a fresh DNS answer.

    A transport made for a shared pool is bound to one host and its approved
    addresses instead (``host`` and ``addresses``): it connects only there,
    whatever the task checked, and refuses requests for any other host.

    A host ``check_url`` approved as ``ViaProxy`` goes through a second
    transport with the proxy set, made with the same TLS settings, so the
    certificate check (and a client certificate) still covers the server.
    """

    def __init__(
        self,
        *args,
        host: str | None = None,
        addresses: tuple[str, ...] | ViaProxy | None = None,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.bound = (host, addresses) if host and addresses is not None else None
        self._settings = kwargs
        self._via_proxy: httpx2.AsyncHTTPTransport | None = None

    def _proxied(self, proxy: str) -> httpx2.AsyncHTTPTransport:
        if self._via_proxy is None:
            self._via_proxy = httpx2.AsyncHTTPTransport(proxy=proxy, **self._settings)
        return self._via_proxy

    async def aclose(self) -> None:
        """Close the direct connections and, if any, those through the proxy."""
        await super().aclose()
        if self._via_proxy is not None:
            await self._via_proxy.aclose()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Send the request to the first approved address that accepts a connection."""
        host = request.url.host.lower()
        if self.bound is not None:
            if host != self.bound[0]:
                raise EgressDenied(f"this connection pool is for {self.bound[0]}, not {host}")
            pinned = self.bound[1]
        else:
            pinned = _PINNED.get().get(host)
        if pinned is None:  # never checked in this task: an IP address, or not a server
            return await super().handle_async_request(request)
        if not pinned:
            # Checked, but nothing to connect to: refuse rather than ask DNS again.
            raise EgressDenied(f"no approved address for {host}")
        if isinstance(pinned, ViaProxy):
            return await self._proxied(pinned.proxy).handle_async_request(request)
        original = request.url
        request.extensions = {**request.extensions, "sni_hostname": host}
        for index, address in enumerate(pinned):
            request.url = original.copy_with(host=address.split("%")[0])
            try:
                return await super().handle_async_request(request)
            except httpx2.ConnectError:
                if index == len(pinned) - 1:
                    raise
            finally:
                request.url = original
        raise AssertionError("unreachable")  # pragma: no cover


def http_client(**kwargs) -> httpx2.AsyncClient:
    """Our HTTP client: pinned addresses, no redirects, no proxy settings from the environment.

    ``trust_env=False``: ``HTTPS_PROXY`` and friends would send internal hosts
    through a proxy too. The only proxy is ``MCPGW_PROXY``, for public hosts.
    """
    verify = kwargs.pop("verify", True)
    return httpx2.AsyncClient(
        transport=PinnedTransport(verify=verify, trust_env=False),
        follow_redirects=False,
        trust_env=False,
        **kwargs,
    )


def make_http_client_factory(tls: TLS | None = None):
    """An MCP-transport client factory: no redirects, no proxy settings from the environment.

    FastMCP's transport follows redirects within the same origin by itself; we
    never follow them across origins, so a key header can't reach another site.
    """
    verify = tls.context() if tls else True

    def factory(headers=None, timeout=None, auth=None, **_ignored) -> httpx2.AsyncClient:
        return http_client(
            headers=headers,
            timeout=timeout or httpx2.Timeout(30.0, read=300.0),
            auth=auth,
            verify=verify,
        )

    return factory
