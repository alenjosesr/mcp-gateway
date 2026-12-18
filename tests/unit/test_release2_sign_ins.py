"""Release 2 sign-ins: token files, signed client assertions, client certificates, the proxy.

Everything here runs in this process against real files, real keys and real
sockets; nothing is mocked except DNS answers.
"""

from __future__ import annotations

import asyncio
import os
import ssl
import uuid
from pathlib import Path

import pytest
from joserfc import jwt
from joserfc.errors import BadSignatureError
from joserfc.jwk import ECKey, RSAKey

from mcpgw import egress, secret_files
from mcpgw.connections import Pools
from mcpgw.crypto import Secret
from mcpgw.egress import EgressDenied, HostRule, ViaProxy, check_url, http_client
from mcpgw.registry.snapshot import SignInSnap
from mcpgw.sign_in.headers import sign
from mcpgw.sign_in.renewal import SignInFailed
from mcpgw.sign_in.service_token import (
    ASSERTION_TYPE,
    build_request,
    client_assertion,
    fetch_token,
)
from mcpgw.sign_in.store import SignInProblem, clean_secrets
from mcpgw.sign_in.types import parse_settings, secret_fields
from mcpgw.tls import TLS
from tests.certs import Authority, ec_key, key_pem, public_pem, rsa_key


@pytest.fixture
def folder(tmp_path):
    """A secrets folder of our own, like MCPGW_SECRETS_DIR."""
    inside = tmp_path / "secrets"
    inside.mkdir()
    secret_files.use_folder(inside)
    yield inside
    secret_files.use_folder(Path("/run/secrets/mcpgw"))


@pytest.fixture(autouse=True)
def no_proxy_and_fresh_dns():
    egress.forget_addresses()
    yield
    egress.use_proxy(None)
    egress.forget_addresses()


def _kubernetes_secret(folder: Path, files: dict[str, str], version: str) -> None:
    """Write files the way Kubernetes' atomic writer does.

    The data goes into a new timestamped folder, ``..data`` is switched to it
    with a rename, and each visible name is a link through ``..data``.
    """
    data = folder / f"..{version}"
    data.mkdir()
    for name, text in files.items():
        (data / name).write_text(text)
    link = folder / "..data_tmp"
    link.symlink_to(data.name)
    link.rename(folder / "..data")
    for name in files:
        if not (folder / name).is_symlink():
            (folder / name).symlink_to(f"..data/{name}")


def _snap(kind: str, settings: dict, values: dict | None = None) -> SignInSnap:
    return SignInSnap(
        id=uuid.uuid4(),
        name="s",
        type=kind,
        settings=parse_settings({**settings, "type": kind}),
        values={k: Secret(v) for k, v in (values or {}).items()},
        header_secrets={},
        bound={},
        used_by=frozenset({"x"}),
        version="1",
    )


# -- token_file: the folder and its links -------------------------------------------------


def test_token_file_names_that_leave_the_folder_are_refused(folder, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "token").write_text("stolen")
    with pytest.raises(ValueError, match=r"'\.\.'"):
        parse_settings({"type": "token_file", "path": "../outside/token"})
    with pytest.raises(secret_files.SecretFileError, match=r"\.\."):
        secret_files.read("a/../../outside/token")
    with pytest.raises(secret_files.SecretFileError, match="is outside the secrets folder"):
        secret_files.read(str(outside / "token"))
    (folder / "link").symlink_to(outside / "token")
    with pytest.raises(secret_files.SecretFileError, match="leads outside"):
        secret_files.read("link")
    # A link to a folder outside, used as a path component, is refused too.
    (folder / "elsewhere").symlink_to(outside)
    with pytest.raises(secret_files.SecretFileError, match="leads outside"):
        secret_files.read("elsewhere/token")


def test_kubernetes_data_links_inside_the_folder_work(folder):
    _kubernetes_secret(folder, {"token": "first-token\n"}, "2026_12_19_10_00_00.1")
    assert (folder / "token").is_symlink()
    assert secret_files.read("token") == "first-token\n"
    assert secret_files.read(str(folder / "token")) == "first-token\n"  # absolute, inside


def test_a_replaced_file_is_read_again_and_an_unchanged_one_is_not(folder, monkeypatch):
    _kubernetes_secret(folder, {"token": "first"}, "v1")
    opened = []
    real_open = os.open
    monkeypatch.setattr(
        secret_files.os, "open", lambda *a, **k: opened.append(a) or real_open(*a, **k)
    )
    assert secret_files.read("token") == "first"
    assert secret_files.read("token") == "first"
    assert len(opened) == 1, "an unchanged file must not be read on every use"
    _kubernetes_secret(folder, {"token": "second"}, "v2")
    assert secret_files.read("token") == "second"
    assert len(opened) == 2


async def test_token_file_is_sent_as_a_bearer_and_follows_the_file(folder):
    _kubernetes_secret(folder, {"token": "abc.def.ghi\n"}, "v1")
    snap = _snap("token_file", {"path": "token"})
    signed = await sign(snap, keeper=None)
    assert signed.headers == {"Authorization": "Bearer abc.def.ghi"}
    assert "abc.def.ghi" in signed.secrets  # masked in answers and logs
    _kubernetes_secret(folder, {"token": "new.token.value"}, "v2")
    assert (await sign(snap, keeper=None)).headers["Authorization"] == "Bearer new.token.value"
    custom = _snap("token_file", {"path": "token", "header": "X-Token", "prefix": ""})
    assert (await sign(custom, keeper=None)).headers == {"X-Token": "new.token.value"}


async def test_a_missing_or_empty_token_file_is_a_sign_in_failure(folder):
    with pytest.raises(SignInFailed, match="doesn't exist"):
        await sign(_snap("token_file", {"path": "nothing"}), keeper=None)
    (folder / "empty").write_text("\n")
    with pytest.raises(SignInFailed, match="empty"):
        await sign(_snap("token_file", {"path": "empty"}), keeper=None)


# -- private_key_jwt -------------------------------------------------------------------------


def _jwt_settings(alg: str, **extra):
    return parse_settings(
        {
            "type": "service_token",
            "token_url": "https://tokens.example.com/oauth/token",
            "client_id": "gateway-client",
            "send_credentials": "private_key_jwt",
            "signing_alg": alg,
            **extra,
        }
    )


@pytest.mark.parametrize(
    ("alg", "make", "jwk"), [("RS256", rsa_key, RSAKey), ("ES256", ec_key, ECKey)]
)
def test_client_assertion_claims_and_signature(alg, make, jwk):
    key = make()
    settings = _jwt_settings(alg, key_id="key-1")
    request = build_request(settings, key_pem(key), "https://gw/mcp")
    form = request["data"]
    assert form["client_assertion_type"] == ASSERTION_TYPE
    assert form["client_id"] == "gateway-client"
    assert "client_secret" not in form and request["auth"] is None
    token = jwt.decode(form["client_assertion"], jwk.import_key(public_pem(key)))
    assert token.header["alg"] == alg and token.header["kid"] == "key-1"
    claims = token.claims
    assert claims["iss"] == claims["sub"] == "gateway-client"
    assert claims["aud"] == "https://tokens.example.com/oauth/token"
    assert claims["exp"] - claims["iat"] == 60
    second = jwt.decode(client_assertion(settings, key_pem(key)), jwk.import_key(public_pem(key)))
    assert second.claims["jti"] != claims["jti"], "each assertion needs a new jti"
    with pytest.raises(BadSignatureError):
        jwt.decode(form["client_assertion"], jwk.import_key(public_pem(make())))


def test_private_key_jwt_needs_a_private_key_of_the_right_kind():
    rs, es = _jwt_settings("RS256"), _jwt_settings("ES256")
    assert secret_fields(rs) == ("private_key",)
    with pytest.raises(SignInProblem, match="private key is required"):
        clean_secrets("service_token", rs, {"client_secret": "x"})
    with pytest.raises(SignInProblem, match="RS256 needs an RSA private key"):
        clean_secrets("service_token", rs, {"private_key": key_pem(ec_key())})
    with pytest.raises(SignInProblem, match="P-256"):
        clean_secrets("service_token", es, {"private_key": key_pem(rsa_key())})
    with pytest.raises(SignInProblem, match="not an unencrypted PEM"):
        clean_secrets("service_token", es, {"private_key": "-----BEGIN NOTHING-----"})
    pem = key_pem(ec_key())
    assert clean_secrets("service_token", es, {"private_key": pem})["values"]["private_key"]


# -- client certificates ----------------------------------------------------------------------


def test_a_pasted_client_certificate_needs_its_own_key():
    ca = Authority()
    mine, other = ca.issue("gw", client=True), ca.issue("other", client=True)
    settings = parse_settings({"type": "none", "client_cert_pem": mine.cert})
    assert secret_fields(settings) == ("client_key",)
    with pytest.raises(SignInProblem, match="client key is required"):
        clean_secrets("none", settings, {})
    with pytest.raises(SignInProblem, match="doesn't belong to the client certificate"):
        clean_secrets("none", settings, {"client_key": other.key})
    assert clean_secrets("none", settings, {"client_key": mine.key})["values"]["client_key"]
    with pytest.raises(ValueError, match="not PEM"):
        parse_settings({"type": "none", "client_cert_pem": "hello"})
    with pytest.raises(ValueError, match="not both"):
        parse_settings(
            {
                "type": "none",
                "client_cert_pem": mine.cert,
                "client_cert_file": "a",
                "client_key_file": "b",
            }
        )


async def test_the_pool_key_differs_by_client_certificate(monkeypatch):
    ca = Authority()
    a, b = ca.issue("a", client=True), ca.issue("b", client=True)

    async def fake(host, port):
        return ["127.0.0.1"]

    monkeypatch.setattr("mcpgw.egress._resolve", fake)
    hosts = {"pool.invalid": HostRule("pool.invalid", "internal", True)}
    url = "https://pool.invalid:9/mcp"

    async def keys():
        await check_url(url, hosts, local_setup=False)
        pools = Pools()
        tls_a, tls_b = TLS(None, a.cert, a.key), TLS(None, b.cert, b.key)
        same = Pools.key(url, TLS(None, a.cert, a.key))
        # Two calls in progress at once, one per certificate: two pools.
        clients = [pools.client(url, tls) for tls in (tls_a, tls_b)]
        count = len(pools.pools)
        for client in clients:
            await client.aclose()
        return Pools.key(url, tls_a), Pools.key(url, tls_b), same, count

    key_a, key_b, same, count = await asyncio.create_task(keys())
    assert key_a != key_b and key_a == same
    assert count == 2


def test_certificate_files_come_from_the_folder_and_are_read_when_used(folder):
    ca = Authority()
    mine = ca.issue("gw", client=True)
    _kubernetes_secret(folder, {"tls.crt": mine.cert, "tls.key": mine.key}, "v1")
    from mcpgw.sign_in.headers import tls_for

    snap = _snap("none", {"client_cert_file": "tls.crt", "client_key_file": "tls.key"})
    tls = tls_for(snap)
    assert tls.cert_pem == mine.cert and isinstance(tls.context(), ssl.SSLContext)
    renewed = ca.issue("gw", client=True)
    _kubernetes_secret(folder, {"tls.crt": renewed.cert, "tls.key": renewed.key}, "v2")
    assert tls_for(snap).cert_pem == renewed.cert
    _kubernetes_secret(folder, {"tls.crt": mine.cert, "tls.key": renewed.key}, "v3")
    with pytest.raises(SignInFailed, match="client certificate or its key can't be used"):
        tls_for(snap)


# -- the company proxy ------------------------------------------------------------------------


class RecordingProxy:
    """A forward proxy that answers every request itself and remembers what it was asked."""

    def __init__(self, body: bytes = b"via proxy") -> None:
        self.requests: list[str] = []
        self.body = body

    async def handle(self, reader, writer):
        line = (await reader.readline()).decode().strip()
        length = 0
        while (header := await reader.readline()) not in (b"\r\n", b""):
            name, _, value = header.decode().partition(":")
            if name.lower() == "content-length":
                length = int(value)
        await reader.readexactly(length)
        self.requests.append(line)
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
            + f"Content-Length: {len(self.body)}\r\n\r\n".encode()
            + self.body
        )
        await writer.drain()
        writer.close()

    async def start(self) -> str:
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"


async def _direct_server():
    async def handle(reader, writer):
        while (await reader.readline()) not in (b"\r\n", b""):
            pass
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\nConnection: close\r\n\r\ndirect")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def test_the_proxy_carries_public_hosts_only(monkeypatch):
    proxy = RecordingProxy()
    egress.use_proxy(await proxy.start())
    direct, port = await _direct_server()
    resolved = []

    async def fake(host, port):
        resolved.append(host)
        if host == "public.example":  # unknown to our DNS: only the proxy can resolve it
            raise EgressDenied(f"can't find the address of {host}")
        return ["127.0.0.1"]

    monkeypatch.setattr("mcpgw.egress._resolve", fake)
    hosts = {
        "public.example": HostRule("public.example", "public", True),
        "internal.invalid": HostRule("internal.invalid", "internal", True),
        "10.0.0.7": HostRule("10.0.0.7", "public", True),
    }

    async def call(url: str) -> str:
        await check_url(url, hosts, local_setup=False)
        async with http_client(timeout=5) as client:
            return (await client.get(url)).text

    try:
        assert await asyncio.create_task(call(f"http://public.example:{port}/mcp")) == "via proxy"
        assert proxy.requests == [f"GET http://public.example:{port}/mcp HTTP/1.1"]
        assert resolved == ["public.example"], "the gateway asks its own DNS first"
        assert await asyncio.create_task(call(f"http://internal.invalid:{port}/mcp")) == "direct"
        assert len(proxy.requests) == 1, "an internal host went through the proxy"
        # The host rules still apply to proxied hosts.
        with pytest.raises(EgressDenied, match="not an allowed host"):
            await check_url("http://other.example/", hosts, local_setup=False)
        with pytest.raises(EgressDenied, match="private address"):
            await check_url("http://10.0.0.7/", hosts, local_setup=False)
        egress.use_proxy(None)
        await check_url(f"http://internal.invalid:{port}/", hosts, local_setup=False)
        assert egress.approved_addresses("internal.invalid") == ("127.0.0.1",)
    finally:
        proxy.server.close()
        direct.close()


async def test_names_our_dns_resolves_to_internal_addresses_never_reach_the_proxy(monkeypatch):
    """The proxy may resolve differently, but what we can see, we refuse."""
    egress.use_proxy("http://127.0.0.1:9")
    answers = {
        "metadata.example": ["169.254.169.254"],
        "mapped.example": ["93.184.216.34", "::ffff:169.254.169.254"],
        "private.example": ["10.0.0.5"],
        "loopback.example": ["127.0.0.1"],
        "good.example": ["93.184.216.34"],
    }

    async def fake(host, port):
        return answers[host]

    monkeypatch.setattr("mcpgw.egress._resolve", fake)
    names = [*answers, "2130706433", "0x7f.1", "0177.0.0.1", "127.1", "0x7f000001"]
    hosts = {name: HostRule(name, "public", True) for name in names}
    for name in ("metadata.example", "mapped.example"):
        with pytest.raises(EgressDenied, match="metadata"):
            await check_url(f"http://{name}/", hosts, local_setup=False)
    for name in ("private.example", "loopback.example"):
        with pytest.raises(EgressDenied, match="private address"):
            await check_url(f"http://{name}/", hosts, local_setup=False)
    for disguised in ("2130706433", "0x7f.1", "0177.0.0.1", "127.1", "0x7f000001"):
        with pytest.raises(EgressDenied, match="unusual form"):
            await check_url(f"http://{disguised}/", hosts, local_setup=False)

    async def good():
        await check_url("http://good.example/", hosts, local_setup=False)
        return egress.approved_addresses("good.example")

    assert isinstance(await asyncio.create_task(good()), ViaProxy)


async def test_token_fetches_to_public_token_urls_use_the_proxy(monkeypatch):
    async def unknown(host, port):
        raise EgressDenied(f"can't find the address of {host}")

    monkeypatch.setattr("mcpgw.egress._resolve", unknown)
    proxy = RecordingProxy(b'{"access_token": "from-proxy", "expires_in": 60}')
    egress.use_proxy(await proxy.start())
    hosts = {"tokens.example": HostRule("tokens.example", "public", True)}
    settings = parse_settings(
        {
            "type": "service_token",
            "token_url": "http://tokens.example/oauth/token",
            "client_id": "cid",
            "send_credentials": "form",
        }
    )

    async def fetch():
        await check_url(str(settings.token_url), hosts, local_setup=False)
        assert isinstance(egress.approved_addresses("tokens.example"), ViaProxy)
        return await fetch_token(settings, Secret("sec"), None)

    try:
        fetched = await asyncio.create_task(fetch())
        assert fetched.token.reveal() == "from-proxy"
        assert proxy.requests == ["POST http://tokens.example/oauth/token HTTP/1.1"]
    finally:
        proxy.server.close()


def test_proxy_setting_is_checked_and_never_echoed():
    from pydantic import ValidationError

    from mcpgw.settings import Settings, explain

    base = {"database_url": "postgresql://x/y", "encryption_keys_file": "/k"}
    assert Settings(**base, proxy="http://proxy.corp:3128/").proxy == "http://proxy.corp:3128"
    assert Settings(**base, proxy="").proxy is None
    for bad in ("socks5://p:1080", "http://user:hunter2@p:3128/path", "proxy:3128"):
        with pytest.raises(ValidationError) as error:
            Settings(**base, proxy=bad)
        assert "hunter2" not in explain(error.value)


def test_plain_sign_ins_stay_readable_for_release_1_copies():
    """A release 1 copy refuses unknown fields, so new fields are stored only when used."""
    from mcpgw.sign_in.types import to_store

    data, fmt = to_store(parse_settings({"type": "fixed", "header": "X-Api-Key"}))
    assert fmt == 1 and not {"client_cert_pem", "client_cert_file", "signing_alg"} & set(data)
    data, fmt = to_store(_jwt_settings("ES256"))
    assert fmt == 2 and data["signing_alg"] == "ES256"
    assert to_store(parse_settings({"type": "token_file", "path": "t"}))[1] == 2
    pem = Authority().issue("gw", client=True).cert
    assert to_store(parse_settings({"type": "none", "client_cert_pem": pem}))[1] == 2


async def test_a_failed_lookup_behind_the_proxy_never_counts_for_a_direct_call(monkeypatch):
    """Switching the proxy off must not turn a cached "unknown name" into an approval."""

    async def unknown(host, port):
        raise EgressDenied(f"can't find the address of {host}")

    monkeypatch.setattr("mcpgw.egress._resolve", unknown)
    hosts = {"far.example": HostRule("far.example", "public", True)}
    egress.use_proxy("http://127.0.0.1:9")
    await check_url("http://far.example/", hosts, local_setup=False)
    assert ("far.example", 80) not in egress._DNS
    egress.use_proxy(None)
    with pytest.raises(EgressDenied, match="can't find the address"):
        await check_url("http://far.example/", hosts, local_setup=False)


async def test_an_empty_answer_is_a_denial_and_never_pinned(monkeypatch):
    async def empty(host, port):
        return []

    monkeypatch.setattr("mcpgw.egress._resolve", empty)
    hosts = {"empty.invalid": HostRule("empty.invalid", "internal", True)}
    with pytest.raises(EgressDenied, match="can't find the address"):
        await check_url("http://empty.invalid/", hosts, local_setup=False)
    assert ("empty.invalid", 80) not in egress._DNS


async def test_a_checked_host_without_addresses_is_refused_not_resolved_again():
    """PinnedTransport never falls back to a fresh DNS answer for a checked host."""

    async def call():
        egress._PINNED.set({"pinned.invalid": ()})
        async with http_client(timeout=2) as client:
            await client.get("http://pinned.invalid/")

    with pytest.raises(EgressDenied, match="no approved address"):
        await asyncio.create_task(call())
    import httpx2

    from mcpgw.egress import PinnedTransport

    bound = PinnedTransport(trust_env=False, host="pinned.invalid", addresses=())
    with pytest.raises(EgressDenied, match="no approved address"):
        await bound.handle_async_request(httpx2.Request("GET", "http://pinned.invalid/"))


def test_a_private_key_is_never_accepted_in_a_certificate_field():
    """Settings are stored as they are and shown back; a pasted bundle would leak the key."""
    mine = Authority().issue("gw", client=True)
    for field in ("client_cert_pem", "ca_pem"):
        with pytest.raises(ValueError, match="contains a private key"):
            parse_settings({"type": "none", field: mine.cert + mine.key})


def test_a_signed_assertion_is_never_sent_in_a_url():
    with pytest.raises(ValueError, match="POST only"):
        _jwt_settings("ES256", method="GET")


def test_an_encrypted_key_file_is_a_sign_in_failure(folder):
    from cryptography.hazmat.primitives import serialization

    from mcpgw.sign_in.headers import tls_for

    ca = Authority()
    mine = ca.issue("gw", client=True)
    key = serialization.load_pem_private_key(mine.key.encode(), None)
    locked = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"pass"),
    ).decode()
    _kubernetes_secret(folder, {"tls.crt": mine.cert, "tls.key": locked}, "v1")
    snap = _snap("none", {"client_cert_file": "tls.crt", "client_key_file": "tls.key"})
    with pytest.raises(SignInFailed, match="can't be used"):
        tls_for(snap)
    pasted = _snap("none", {"client_cert_pem": mine.cert})  # its key was never stored
    with pytest.raises(SignInFailed, match="key is missing"):
        tls_for(pasted)


def test_diagnosis_does_not_blame_the_certificate_for_a_reset_handshake(monkeypatch):
    """Only a named alert, or a close after a finished handshake, points at the certificate."""
    import socket as socket_module
    import threading

    from mcpgw.upstream import CLOSED_AFTER_HANDSHAKE, _listen

    listener = socket_module.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def drop_at_once():
        conn, _ = listener.accept()
        conn.close()  # mid-handshake, like a load balancer reset

    threading.Thread(target=drop_at_once, daemon=True).start()
    try:
        result = _listen("127.0.0.1", port, "127.0.0.1", ssl.create_default_context())
    finally:
        listener.close()
    assert result is None and result != CLOSED_AFTER_HANDSHAKE


async def test_a_new_address_for_a_signed_assertion_needs_only_its_secret_headers():
    """The private key never reaches the server, so it isn't asked for again."""
    from mcpgw.crypto import Vault
    from mcpgw.db.models import SignIn
    from mcpgw.sign_in.store import bind_server

    vault = Vault([Vault.new_key().encode()])
    settings = _jwt_settings("ES256", extra_headers=[{"name": "X-Api-Key", "secret": True}])
    values = {"private_key": key_pem(ec_key())}
    blob = {"values": values, "headers": {"X-Api-Key": "k-123"}, "bound": {"servers": {}}}
    row = SignIn(name="s", type="service_token", used_by=["a"])
    row.settings, row.secret = settings.model_dump(mode="json"), vault.encrypt_json(blob)
    with pytest.raises(SignInProblem, match="doesn't match"):
        await bind_server(None, vault, row, "b", "https://b/mcp", {"header:X-Api-Key": "wrong"})
    await bind_server(None, vault, row, "b", "https://b/mcp", {"header:X-Api-Key": "k-123"})
    assert vault.decrypt_json(row.secret)["bound"]["servers"]["b"] == "https://b/mcp"
