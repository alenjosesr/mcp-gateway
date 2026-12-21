"""Unit tests for sign-in settings, token answers, egress checks and limits."""

from __future__ import annotations

import base64
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx2
import pytest

from mcpgw.crypto import Secret
from mcpgw.egress import EgressDenied, HostRule, check_url
from mcpgw.gateway.limits import LimitReached, Limits
from mcpgw.registry.snapshot import SignInSnap
from mcpgw.sign_in import renewal
from mcpgw.sign_in.renewal import REVOKED_PER_MINUTE, Cached, SignInFailed, TokenKeeper
from mcpgw.sign_in.service_token import (
    Fetched,
    FetchError,
    build_request,
    read_answer,
    resource_urls,
)
from mcpgw.sign_in.store import SignInProblem, clean_secrets
from mcpgw.sign_in.types import form_schemas, parse_settings

NOW = datetime(2026, 12, 18, tzinfo=UTC)


def _st(**kw):
    return parse_settings(
        {"type": "service_token", "token_url": "https://t.example/token", "client_id": "cid", **kw}
    )


def test_forbidden_header_names():
    for bad in ("Host", "cookie", "Content-Type", "Mcp-Session-Id", "Bad Header"):
        with pytest.raises(ValueError):
            parse_settings({"type": "fixed", "header": bad})
    assert parse_settings({"type": "fixed", "header": "X-Api-Key"}).header == "X-Api-Key"


def test_unknown_settings_rejected():
    with pytest.raises(ValueError):
        parse_settings({"type": "basic", "username": "u", "surprise": 1})


TICKETS = "https://tickets.example/mcp"


def test_request_shapes():
    basic = build_request(_st(), "sec", [TICKETS])
    assert basic["auth"] is not None and basic["data"]["resource"] == TICKETS
    headers = build_request(
        _st(
            send_credentials="headers", credential_names={"id": "X-Client-Id", "secret": "X-Secret"}
        ),
        "sec",
        [],
    )
    assert headers["headers"]["X-Secret"] == "sec" and "resource" not in headers["data"]
    as_json = build_request(
        _st(send_credentials="json", grant_type=None, extra_fields={"scope": "a b"}), "sec", []
    )
    assert as_json["json"] == {"scope": "a b", "client_id": "cid", "client_secret": "sec"}
    no_resource = build_request(_st(send_resource=False), "sec", [TICKETS])
    assert "resource" not in no_resource["data"]


def test_resource_names_each_server_the_token_is_for():
    """Issue #63: RFC 8707 ``resource`` is the server's canonical address, once per server."""
    docs = "https://docs.example/mcp"
    one = httpx2.Request(**_send(build_request(_st(), "sec", [TICKETS])))
    assert parse_qs(one.content.decode())["resource"] == [TICKETS]
    both = httpx2.Request(**_send(build_request(_st(), "sec", [docs, TICKETS])))
    assert parse_qs(both.content.decode())["resource"] == [docs, TICKETS]
    as_get = httpx2.Request(**_send(build_request(_st(method="GET"), "sec", [docs, TICKETS])))
    assert parse_qs(as_get.url.query.decode())["resource"] == [docs, TICKETS]
    # A token service that wants another value keeps its override.
    other = build_request(_st(extra_fields={"resource": "api://tickets"}), "sec", [TICKETS])
    assert other["data"]["resource"] == "api://tickets"
    assert resource_urls(["HTTPS://Tickets.Example:443/mcp/?x=1", TICKETS]) == [TICKETS]


def _send(request: dict) -> dict:
    """``build_request``'s arguments for ``httpx2.Request``, which takes no ``auth``."""
    return {k: v for k, v in request.items() if k != "auth"}


async def test_tokens_are_fetched_for_the_servers_using_the_sign_in(monkeypatch):
    """Issue #63: the token service hears the servers' addresses, not the gateway's /mcp."""
    asked = []

    async def check_url(url, hosts, *, local_setup):
        pass

    async def fetch_token(settings, secret, resources):
        asked.append(resources)
        return Fetched(Secret("t"), NOW, NOW + timedelta(minutes=10))

    monkeypatch.setattr(renewal, "check_url", check_url)
    monkeypatch.setattr(renewal, "fetch_token", fetch_token)
    snap = replace(
        _snap(),
        bound={"servers": {"tickets": "https://Tickets.Example/mcp/", "gone": "https://old/mcp"}},
        used_by=frozenset({"tickets", "docs"}),  # docs isn't confirmed yet, gone has left
    )
    await TokenKeeper(None, None)._fetch(snap)
    assert asked == [[TICKETS]]


def test_read_answer_custom_fields():
    s = _st(response={"token": "data.token", "expires_in_ms": "data.ttl", "expires_in": None})
    got = read_answer(s, {"data": {"token": "abc", "ttl": 60000}}, NOW)
    assert got.token.reveal() == "abc" and got.expires_at == NOW + timedelta(seconds=60)


def test_read_answer_jwt_exp_and_default():
    exp = int((NOW + timedelta(minutes=7)).timestamp())
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    jwt = f"e30.{payload}.sig"
    s = _st(response={"token": "access_token", "expires_in": None})
    assert read_answer(s, {"access_token": jwt}, NOW).expires_at == datetime.fromtimestamp(exp, UTC)
    assert read_answer(s, {"access_token": "opaque"}, NOW).expires_at == NOW + timedelta(
        seconds=300
    )


def test_error_with_status_200_is_an_error():
    with pytest.raises(FetchError, match="invalid_client"):
        read_answer(_st(), {"error": "invalid_client"}, NOW)


def test_read_answer_expiry_formats_from_real_token_services():
    """Audit finding 2 (#34): a date without an offset is UTC; an unreadable value is a FetchError.

    A naive datetime used to make every later ``usable_until`` comparison raise
    TypeError, and ``"3600s"`` raised ValueError outside FetchError.
    """
    at = _st(response={"token": "access_token", "expires_in": None, "expires_at": "exp"})
    got = read_answer(at, {"access_token": "t", "exp": "2026-12-18T01:00:00"}, NOW)
    assert got.expires_at == NOW + timedelta(hours=1) and got.expires_at.tzinfo is not None
    cached = Cached(got.token, got.issued_at, got.expires_at, 1, "v")
    assert NOW < cached.usable_until() < got.expires_at

    for body in (
        {"access_token": "t", "expires_in": "3600s"},
        {"access_token": "t", "expires_in": "inf"},
    ):
        with pytest.raises(FetchError, match="can't read when the token expires"):
            read_answer(_st(), body, NOW)
    for raw in ("next tuesday", 1e20):
        with pytest.raises(FetchError, match="'exp'"):
            read_answer(at, {"access_token": "t", "exp": raw}, NOW)
    in_ms = _st(response={"token": "access_token", "expires_in": None, "expires_in_ms": "ms"})
    with pytest.raises(FetchError):
        read_answer(in_ms, {"access_token": "t", "ms": [1]}, NOW)

    huge = base64.urlsafe_b64encode(json.dumps({"exp": 1e20}).encode()).decode().rstrip("=")
    no_expiry = _st(response={"token": "access_token", "expires_in": None})
    fallback = read_answer(no_expiry, {"access_token": f"e30.{huge}.sig"}, NOW)
    assert fallback.expires_at == NOW + timedelta(seconds=300)  # a hint we can't read is ignored


async def test_unreadable_expiry_is_backed_off_not_fetched_on_every_call():
    """Audit finding 2 (#34): the failure is stored with a backoff like any failed fetch."""
    keeper = TokenKeeper(_DatabaseAway(), vault=None)
    snap = _snap()

    async def fetch(sign_in: SignInSnap) -> Fetched:
        keeper.fetches += 1
        body = {"access_token": "t", "expires_in": "3600s"}
        return read_answer(sign_in.settings, body, datetime.now(UTC))

    keeper._fetch = fetch
    for _ in range(3):
        with pytest.raises(SignInFailed, match="can't read when the token expires"):
            await keeper.get(snap)
    assert keeper.fetches == 1


def test_renewal_timing():
    short = Cached(None, NOW, NOW + timedelta(minutes=2), 1, "v")
    assert short.usable_until() == NOW + timedelta(seconds=108)  # 10% early under 5 minutes
    long = Cached(None, NOW, NOW + timedelta(hours=1), 1, "v")
    assert long.usable_until() == NOW + timedelta(minutes=59, seconds=30)
    assert long.renew_from() == NOW + timedelta(minutes=48)


def _snap() -> SignInSnap:
    return SignInSnap(
        id=uuid.uuid4(),
        name="t",
        type="service_token",
        settings=_st(),
        values={"client_secret": Secret("s")},
        header_secrets={},
        bound={},
        used_by=frozenset(),
        version="v1",
    )


def _token(generation: int, left: timedelta = timedelta(minutes=9)) -> Cached:
    """A 10-minute token with ``left`` to live."""
    now = datetime.now(UTC)
    return Cached(
        Secret(f"t{generation}"), now + left - timedelta(minutes=10), now + left, generation, "v1"
    )


class _DatabaseAway:
    """Postgres can't be reached: every renewal session fails to connect."""

    def renewal_session(self):
        raise ConnectionRefusedError("the database is away")


def _keeper_without_database(error: FetchError | None = None) -> TokenKeeper:
    keeper = TokenKeeper(_DatabaseAway(), vault=None)

    async def fetch(_: SignInSnap) -> Fetched:
        keeper.fetches += 1
        if error is not None:
            raise error
        now = datetime.now(UTC)
        return Fetched(Secret("fresh"), now, now + timedelta(minutes=10))

    keeper._fetch = fetch
    return keeper


async def test_database_and_token_service_down_back_off():
    """Callers don't each wait for both time limits; an old token stands in to its expiry."""
    keeper = _keeper_without_database(FetchError("the token service is down"))
    snap = _snap()
    for _ in range(3):
        with pytest.raises(SignInFailed, match="the token service is down"):
            await keeper.get(snap)
    assert keeper.fetches == 1

    # In its last 30 s a token isn't handed out normally, but it beats nothing...
    old = keeper._cache[snap.id] = _token(0, left=timedelta(seconds=10))
    assert await keeper.get(snap) is old
    # ...unless the server has just refused it.
    with pytest.raises(SignInFailed):
        await keeper.renew_after_refusal(snap, old)
    assert keeper.fetches == 1


async def test_token_fetched_just_before_the_database_failed_is_kept():
    """The fetch worked but saving it didn't: the in-memory renewal doesn't fetch again."""
    keeper = _keeper_without_database()
    snap = _snap()

    async def fetch_then_lose_database(sign_in: SignInSnap, refused_generation: int | None):
        fetched = await keeper._fetch(sign_in)
        keeper._remember(
            sign_in.id,
            Cached(fetched.token, fetched.issued_at, fetched.expires_at, 1, sign_in.version),
        )
        raise ConnectionResetError("lost the database during the commit")

    keeper._renew_locked = fetch_then_lose_database
    assert (await keeper.get(snap)).token == "fresh"
    assert keeper.fetches == 1


async def test_renewals_after_a_refusal_are_capped(monkeypatch):
    """Revoked: at once, up to 5 a minute (one bad replica can't cause endless fetches).

    Refused on first use: once a minute.
    """
    clock = [1000.0]
    monkeypatch.setattr(renewal, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    keeper = TokenKeeper(None, None)

    async def renew(sign_in: SignInSnap, refused_generation: int | None) -> Cached:
        return keeper._remember(sign_in.id, _token(refused_generation + 1))

    keeper._renew = renew
    snap = _snap()
    token = keeper._remember(snap.id, _token(0))
    for _ in range(REVOKED_PER_MINUTE):
        keeper.worked(snap.id, token)
        token = await keeper.renew_after_refusal(snap, token)
        assert token is not None
        clock[0] += 1
    keeper.worked(snap.id, token)
    assert await keeper.renew_after_refusal(snap, token) is None
    clock[0] += 60
    token = await keeper.renew_after_refusal(snap, token)
    assert token is not None

    # This token never worked: the next refusal waits a minute.
    clock[0] += 30
    assert await keeper.renew_after_refusal(snap, token) is None
    clock[0] += 30
    assert await keeper.renew_after_refusal(snap, token) is not None


def test_clean_secrets_catches_pasted_line_break():
    s = parse_settings({"type": "fixed"})
    assert clean_secrets("fixed", s, {"value": "  abc  "}) == {
        "values": {"value": "abc"},
        "headers": {},
    }
    with pytest.raises(SignInProblem, match="required"):
        clean_secrets("fixed", s, {})
    with pytest.raises(SignInProblem, match="Unknown"):
        clean_secrets("fixed", s, {"value": "a", "other": "b"})


def test_secret_header_value_needed():
    s = parse_settings({"type": "none", "extra_headers": [{"name": "X-Key", "secret": True}]})
    with pytest.raises(SignInProblem):
        clean_secrets("none", s, {})
    assert clean_secrets("none", s, {"header:X-Key": "v"})["headers"] == {"X-Key": "v"}


def test_form_schemas_cover_every_type():
    schemas = form_schemas()
    assert set(schemas) == {"none", "fixed", "basic", "service_token", "token_file"}
    assert schemas["service_token"]["secrets"] == ["client_secret"]


# -- egress -------------------------------------------------------------------------------

HOSTS = {
    "localhost": HostRule("localhost", "internal", True),
    "public.example": HostRule("public.example", "public", False),
}


async def test_host_must_be_allowed():
    with pytest.raises(EgressDenied, match="not an allowed host"):
        await check_url("https://elsewhere.example/mcp", HOSTS, local_setup=False)


async def test_https_required_unless_accepted():
    with pytest.raises(EgressDenied, match="HTTPS"):
        await check_url("http://public.example/mcp", HOSTS, local_setup=False)
    await check_url("http://localhost:9/mcp", HOSTS, local_setup=False)


async def test_public_host_must_resolve_public(monkeypatch):
    async def fake(host, port):
        return ["10.0.0.5"]

    monkeypatch.setattr("mcpgw.egress._resolve", fake)
    with pytest.raises(EgressDenied, match="private address"):
        await check_url("https://public.example/mcp", HOSTS, local_setup=False)


async def test_metadata_always_blocked(monkeypatch):
    async def fake(host, port):
        return ["169.254.169.254"]

    monkeypatch.setattr("mcpgw.egress._resolve", fake)
    hosts = {
        "meta": HostRule("meta", "internal", True),
        "host.containers.internal": HostRule("host.containers.internal", "internal", True),
    }
    with pytest.raises(EgressDenied, match="metadata"):
        await check_url("http://meta/", hosts, local_setup=True)
    with pytest.raises(EgressDenied):
        await check_url("http://host.containers.internal/", hosts, local_setup=False)
    await check_url("http://host.containers.internal/", hosts, local_setup=True)


@pytest.mark.parametrize(
    "address",
    ["100.100.100.200", "fd20:ce::254", "fd00:ec2::254", "169.254.169.254"],
)
async def test_cloud_metadata_blocked_even_for_internal_hosts(monkeypatch, address):
    """Alibaba (100.100.100.200) and GCP IPv6 (fd20:ce::254) metadata aren't link-local."""

    async def fake(host, port):
        return [address]

    monkeypatch.setattr("mcpgw.egress._resolve", fake)
    monkeypatch.setattr("mcpgw.egress._DNS", {})  # no answer cached by another case
    hosts = {"meta": HostRule("meta", "internal", True)}
    with pytest.raises(EgressDenied, match="metadata"):
        await check_url("http://meta/", hosts, local_setup=False)


async def test_neighbour_of_metadata_address_is_allowed_for_internal_hosts(monkeypatch):
    async def fake(host, port):
        return ["fd20:ce::253"]

    monkeypatch.setattr("mcpgw.egress._resolve", fake)
    monkeypatch.setattr("mcpgw.egress._DNS", {})
    await check_url("http://meta/", {"meta": HostRule("meta", "internal", True)}, local_setup=False)


# -- limits -------------------------------------------------------------------------------


def test_rate_limit():
    limits = Limits()
    app = uuid.uuid4()
    limits.take(app, 2)
    limits.take(app, 2)
    with pytest.raises(LimitReached):
        limits.take(app, 2)


def test_a_limit_of_one_allows_the_first_call():
    # A new bucket used to start a hair below full and refuse its first call.
    limits = Limits()
    app = uuid.uuid4()
    limits.take(app, 1)
    with pytest.raises(LimitReached):
        limits.take(app, 1)


async def test_in_flight_cap():
    limits = Limits()
    copy = uuid.uuid4()
    async with limits.slot(copy, 1):
        with pytest.raises(LimitReached):
            async with limits.slot(copy, 1):
                pass
    async with limits.slot(copy, 1):
        assert limits.in_flight() == 1


def test_skip_never_drops_last_copy():
    limits = Limits()
    a, b = uuid.uuid4(), uuid.uuid4()
    limits.connection_failed(a)
    assert limits.order([a, b]) == [b, a]
    assert limits.order([a]) == [a]
    for _ in range(3):
        limits.timed_out(b)
    assert limits.order([a, b])[-1] in (a, b)
