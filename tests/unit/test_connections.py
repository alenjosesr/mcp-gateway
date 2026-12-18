"""Shared connections to servers (``mcpgw.connections``) never weaken address pinning.

Each test runs a small HTTP/1.1 server that keeps connections open, the way
real servers do, and records which connection carried which request. So a
test can tell a reused connection from a new one.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import ipaddress
import ssl
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
import pytest

from mcpgw import egress
from mcpgw.connections import Pools
from mcpgw.egress import HostRule, check_url
from mcpgw.tls import TLS

HOST = "pool.invalid"  # not in DNS: a request only works through the pinned address
HOSTS = {HOST: HostRule(HOST, "internal", True)}


@pytest.fixture(autouse=True)
def fresh_dns(monkeypatch):
    egress.forget_addresses()
    yield
    egress.forget_addresses()


@dataclass
class KeepAliveServer:
    """Answers every request on a connection it keeps open; remembers what came on which."""

    name: str
    connections: int = 0
    requests: list[tuple[int, dict[str, str]]] = field(default_factory=list)
    server: asyncio.Server | None = None
    #: connection number -> the common name of the client certificate it presented
    peers: dict[int, str] = field(default_factory=dict)

    async def handle(self, reader, writer):
        self.connections += 1
        number = self.connections
        if (tls := writer.get_extra_info("ssl_object")) and (cert := tls.getpeercert()):
            self.peers[number] = dict(x[0] for x in cert["subject"])["commonName"]
        try:
            while True:
                line = await reader.readline()
                if not line:
                    return
                headers = {}
                while (line := await reader.readline()) not in (b"\r\n", b""):
                    name, _, value = line.decode().partition(":")
                    headers[name.strip().lower()] = value.strip()
                self.requests.append((number, headers))
                body = self.name.encode()
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode()
                    + body
                )
                await writer.drain()
        except (ConnectionError, ssl.SSLError):
            return
        finally:
            writer.close()

    async def start(self, host: str, port: int = 0, tls: ssl.SSLContext | None = None) -> int:
        self.server = await asyncio.start_server(self.handle, host, port, ssl=tls)
        return self.server.sockets[0].getsockname()[1]

    def close(self) -> None:
        self.server.close()


def _authority(name: str):
    """A certificate authority that signed a certificate for ``pool.invalid`` and 127.0.0.1.

    Returns the authority's PEM text and a server TLS context with the certificate.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(HOST), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    import tempfile
    from pathlib import Path

    folder = Path(tempfile.mkdtemp())
    (folder / "cert.pem").write_text(pem)
    (folder / "key.pem").write_bytes(key_pem)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "cert.pem", folder / "key.pem")
    return pem, context


def _dns(monkeypatch, answer: list[str]) -> None:
    async def fake(host, port):
        return list(answer)

    monkeypatch.setattr("mcpgw.egress._resolve", fake)


async def _get(pools: Pools, url: str, ca_pem: str | None = None, **headers) -> str:
    """Check the URL, then send one request over a pooled client, as a call does."""

    async def call() -> str:
        await check_url(url, HOSTS, local_setup=False)
        tls = TLS(ca_pem) if ca_pem else None
        async with pools.client(url, tls, headers=headers, timeout=5) as client:
            return (await client.get(url)).text

    return await asyncio.create_task(call())  # its own task, like each call: own pins


async def test_calls_share_a_connection_but_never_headers(monkeypatch):
    """A connection is reused after the MCP SDK closed its client, without the old headers."""
    server = KeepAliveServer("a")
    port = await server.start("127.0.0.1")
    _dns(monkeypatch, ["127.0.0.1"])
    pools = Pools()
    url = f"http://{HOST}:{port}/mcp"
    try:
        assert await _get(pools, url, **{"X-Api-Key": "first-secret"}) == "a"
        assert await _get(pools, url, Authorization="Bearer second") == "a"
        assert server.connections == 1, "the second call should reuse the open connection"
        (_, first), (_, second) = server.requests
        assert first["x-api-key"] == "first-secret" and "authorization" not in first
        assert second["authorization"] == "Bearer second" and "x-api-key" not in second
        assert second["host"] == f"{HOST}:{port}"
    finally:
        server.close()


async def test_a_new_address_never_uses_the_old_connection(monkeypatch):
    """After DNS moves the host and the cached answer expires, calls go to the new address.

    Both servers listen on the same port, one on 127.0.0.1 and one on ::1.
    The open connection to the old address must not be used again.
    """
    old, new = KeepAliveServer("old"), KeepAliveServer("new")
    port = await old.start("127.0.0.1")
    try:
        await new.start("::1", port)
    except OSError:
        old.close()
        pytest.skip("no IPv6 loopback, or the port is taken there")
    pools = Pools()
    url = f"http://{HOST}:{port}/mcp"
    try:
        monkeypatch.setattr(egress, "DNS_CACHE_S", 0.3)
        _dns(monkeypatch, ["127.0.0.1"])
        assert await _get(pools, url) == "old"
        _dns(monkeypatch, ["::1"])
        # Within DNS_CACHE_S the approved answer is reused, and pinned as before.
        assert await _get(pools, url) == "old"
        assert old.connections == 1
        await asyncio.sleep(0.35)
        assert await _get(pools, url) == "new"
        assert await _get(pools, url) == "new"
        assert old.connections == 1 and len(old.requests) == 2
        assert len(pools.pools) == 1, "the pool for the old address should be closed"
    finally:
        old.close()
        new.close()


async def test_a_refused_dns_answer_is_not_kept(monkeypatch):
    """A cached answer is checked against the current rules on every call."""
    _dns(monkeypatch, ["10.0.0.5"])
    await check_url(f"http://{HOST}/", HOSTS, local_setup=False)
    public = {HOST: HostRule(HOST, "public", True)}
    with pytest.raises(egress.EgressDenied, match="private address"):
        await check_url(f"http://{HOST}/", public, local_setup=False)
    _dns(monkeypatch, ["169.254.169.254"])
    with pytest.raises(egress.EgressDenied, match="metadata"):
        await check_url(f"http://{HOST}/", HOSTS, local_setup=False)


async def test_a_new_certificate_authority_never_uses_the_old_connection(monkeypatch):
    """A connection verified with one authority is not reused once the sign-in names another.

    The server's certificate is signed by the first authority only. With the
    second one, the call must open a new connection, and that one must fail
    the certificate check.
    """
    first_pem, tls = _authority("first")
    second_pem, _ = _authority("second")
    server = KeepAliveServer("tls")
    port = await server.start("127.0.0.1", tls=tls)
    _dns(monkeypatch, ["127.0.0.1"])
    pools = Pools()
    url = f"https://{HOST}:{port}/mcp"
    try:
        assert await _get(pools, url, first_pem) == "tls"
        assert await _get(pools, url, first_pem) == "tls"
        assert server.connections == 1
        with pytest.raises(httpx2.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            await _get(pools, url, second_pem)
        assert len(server.requests) == 2, "a request went over the old, verified connection"
    finally:
        server.close()


async def test_a_pool_only_ever_connects_to_its_own_host(monkeypatch):
    """A pooled client used for another host is refused, whatever that task checked."""
    server = KeepAliveServer("a")
    port = await server.start("127.0.0.1")
    _dns(monkeypatch, ["127.0.0.1"])
    pools = Pools()
    url = f"http://{HOST}:{port}/mcp"
    try:

        async def call():
            await check_url(url, HOSTS, local_setup=False)
            other = "other.invalid"
            await check_url(
                f"http://{other}:{port}/",
                {other: HostRule(other, "internal", True)},
                local_setup=False,
            )
            async with pools.client(url, None, timeout=5) as client:
                with pytest.raises(egress.EgressDenied, match="pool is for"):
                    await client.get(f"http://{other}:{port}/")

        await asyncio.create_task(call())
        assert server.requests == []
    finally:
        server.close()


async def test_two_servers_on_one_host_never_share_a_connection(monkeypatch):
    """Servers at /a and /b may have different sign-ins: each gets its own connections."""
    server = KeepAliveServer("a")
    port = await server.start("127.0.0.1")
    _dns(monkeypatch, ["127.0.0.1"])
    pools = Pools()
    try:
        await _get(pools, f"http://{HOST}:{port}/a/mcp")
        await _get(pools, f"http://{HOST}:{port}/b/mcp")
        await _get(pools, f"http://{HOST}:{port}/a/mcp")
        assert [n for n, _ in server.requests] == [1, 2, 1]
    finally:
        server.close()


async def test_forgetting_an_address_makes_the_next_check_ask_dns_again(monkeypatch):
    asked = []

    async def fake(host, port):
        asked.append(host)
        return ["127.0.0.1"]

    monkeypatch.setattr("mcpgw.egress._resolve", fake)
    url = f"http://{HOST}:9/mcp"
    await check_url(url, HOSTS, local_setup=False)
    await check_url(url, HOSTS, local_setup=False)
    assert len(asked) == 1
    egress.forget_address(url)
    await check_url(url, HOSTS, local_setup=False)
    assert len(asked) == 2


async def test_two_client_certificates_never_share_a_connection(monkeypatch):
    """A connection that presented one client certificate is never used with another.

    The server demands a client certificate and remembers which one each
    connection presented. Calls with certificate A, then B, then A again must
    arrive as A on A's connection and B on its own.
    """
    from tests.certs import Authority

    ca = Authority("pool authority")
    served = ca.issue(HOST, server_names=[HOST, "127.0.0.1"])
    a, b = ca.issue("client-a", client=True), ca.issue("client-b", client=True)
    folder = Path(tempfile.mkdtemp())
    (folder / "cert.pem").write_text(served.cert)
    (folder / "key.pem").write_text(served.key)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(folder / "cert.pem", folder / "key.pem")
    tls.load_verify_locations(cadata=ca.pem)
    tls.verify_mode = ssl.CERT_REQUIRED
    server = KeepAliveServer("mtls")
    port = await server.start("127.0.0.1", tls=tls)
    _dns(monkeypatch, ["127.0.0.1"])
    pools = Pools()
    url = f"https://{HOST}:{port}/mcp"

    async def call(client_cert) -> str:
        await check_url(url, HOSTS, local_setup=False)
        with_cert = TLS(ca.pem, client_cert.cert, client_cert.key)
        async with pools.client(url, with_cert, timeout=5) as client:
            return (await client.get(url)).text

    try:
        for client_cert in (a, b, a):
            # Each call holds its lease while the next starts, like overlapping calls.
            assert await asyncio.create_task(call(client_cert)) == "mtls"
        seen = [server.peers[number] for number, _ in server.requests]
        assert seen == ["client-a", "client-b", "client-a"]
    finally:
        server.close()
