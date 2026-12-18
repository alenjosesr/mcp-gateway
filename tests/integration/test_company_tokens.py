"""Company tokens on ``/mcp``, with real tokens from a real Keycloak (ADR sections 10 and 11).

Two gateway copies with ``MCPGW_OIDC_ISSUER`` set to the test realm. The app
``support-assistant`` may use two ticket tools; ``delete_ticket`` only for
people in ``/support-leads`` and the docs only for people in ``/staff``. Its
service account is in ``/support-leads`` too, and still never gets the groups
rule: a client-credentials token has no person.
"""

from __future__ import annotations

import asyncio
import re
import time
from types import SimpleNamespace

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy.ext.asyncio import create_async_engine

from mcpgw.crypto import Vault
from mcpgw.db.models import CODE_FORMAT
from mcpgw.oidc import LEEWAY_S, PRESETS, read_caller
from mcpgw.registry.snapshot import load
from mcpgw.settings import Settings
from tests.conftest import LOGS
from tests.helpers import Stack, docs_body, eventually, tickets_body
from tests.keycloak import AUDIENCE, Keycloak

pytestmark = pytest.mark.asyncio(loop_scope="session")

APP = "support-assistant"
RULES = [
    {"server": "tickets", "tools": ["search_tickets", "get_ticket"]},
    {"server": "tickets", "tools": ["delete_ticket"], "groups": ["/support-leads"]},
    {"server": "docs", "tools": "all-approved", "groups": ["/staff"]},
]
EVERYONE = {"tickets_search_tickets", "tickets_get_ticket"}


@pytest.fixture(scope="module")
def keycloak():
    """Keycloak with the test realms; removed with its volumes even when a test fails."""
    kc = Keycloak()
    yield kc
    kc.close()


@pytest.fixture(scope="module")
def gw(pg, samples, keycloak):
    """Two copies that accept the test realm's tokens, and the apps the tests use."""
    stack = Stack(
        pg,
        LOGS / "test_company_tokens",
        extra_env={
            "MCPGW_OIDC_ISSUER": keycloak.issuer("acme"),
            "MCPGW_OIDC_AUDIENCE": AUDIENCE,
            "MCPGW_OIDC_PRESET": "keycloak",
        },
    ).start()
    try:
        stack.add_server(tickets_body(samples))
        stack.add_server(docs_body(samples))
        key = stack.add_app(APP, RULES)
        stack.add_app("short", [{"server": "tickets", "tools": ["search_tickets"]}])
        for app, client in ((APP, "support-assistant"), ("short", "short-lived")):
            r = stack.api("POST", f"/api/apps/{app}/clients", json={"client_id": client})
            assert r.status_code == 201, r.text
        # Fetched now and checked last: it expires 2 s after this.
        expiring = keycloak.app_token("short-lived")
        expires_at = time.time() + 2
        yield SimpleNamespace(stack=stack, key=key, expiring=expiring, expires_at=expires_at)
    finally:
        stack.stop()


def ping(url: str, token: str) -> int:
    """The HTTP status ``/mcp`` gives this token."""
    return httpx2.post(
        url + "/",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    ).status_code


async def names(url: str, token: str) -> set[str]:
    async with Client(url, auth=token) as c:
        return {t.name for t in await c.list_tools()}


async def until_accepted(gw, token: str) -> None:
    for copy in (0, 1):
        await eventually(lambda copy=copy: _ok(ping(gw.stack.mcp(copy), token) == 200))


async def _ok(value: bool) -> bool:
    return value


def unknown(gw) -> set[str]:
    return {c["client_id"] for c in gw.stack.api("GET", "/api/unknown-clients").json()}


# -- an app (client credentials) ------------------------------------------------------------


async def test_real_service_account_token_is_never_a_person(keycloak):
    """A real client-credentials token, from a service account that is in the group."""
    claims = _claims(keycloak.app_token())
    assert claims["preferred_username"] == "service-account-support-assistant"
    assert "/support-leads" in claims["groups"]  # it would match the groups rule as a person
    assert claims["sub"] != claims["azp"]  # so "sub isn't the client ID" proves nothing
    assert read_caller(claims, PRESETS["keycloak"]).person is None
    # And the generic preset without a configured sign of a person: none either.
    assert read_caller({**claims, "client_id": claims["azp"]}, PRESETS["generic"]).person is None
    # The password grant, by contrast, is a person.
    ada = read_caller(_claims(keycloak.person_token("ada")), PRESETS["keycloak"])
    assert ada.person and ada.groups == {"/support-leads"}


async def test_app_token_gets_the_rules_without_groups(gw, keycloak):
    token = keycloak.app_token()
    await until_accepted(gw, token)
    for copy in (0, 1):
        assert await names(gw.stack.mcp(copy), token) == EVERYONE
    async with Client(gw.stack.mcp(1), auth=token) as c:
        ticket = await c.call_tool("tickets_get_ticket", {"number": 1})
        assert ticket.data
        # Its service account is in /support-leads, but there is no person.
        with pytest.raises(ToolError, match="Unknown tool"):
            await c.call_tool("tickets_delete_ticket", {"number": 99999})

    async def logged():
        rows = gw.stack.api("GET", "/api/activity/calls", params={"app": APP}).json()["items"]
        return [r for r in rows if r["tool"] in ("get_ticket", "delete_ticket")]

    rows = await eventually(logged)
    assert all(r["person"] is None for r in rows)
    assert {r["result"] for r in rows} <= {"ok", "not_allowed"}


# -- a person, with groups --------------------------------------------------------------------


async def test_groups_rules_match_only_their_group(gw, keycloak):
    ada, bob = keycloak.person_token("ada"), keycloak.person_token("bob")
    await until_accepted(gw, ada)
    for copy in (0, 1):
        ada_sees = await names(gw.stack.mcp(copy), ada)
        assert ada_sees == EVERYONE | {"tickets_delete_ticket"}
        bob_sees = await names(gw.stack.mcp(copy), bob)
        assert EVERYONE < bob_sees and "tickets_delete_ticket" not in bob_sees
        assert any(n.startswith("docs_") for n in bob_sees)
    async with Client(gw.stack.mcp(), auth=ada) as c:
        # A ticket nobody has: the sample server is shared with other test modules.
        await c.call_tool("tickets_delete_ticket", {"number": 99999})
    async with Client(gw.stack.mcp(), auth=bob) as c:
        with pytest.raises(ToolError, match="Unknown tool"):
            await c.call_tool("tickets_delete_ticket", {"number": 99999})

    async def logged():
        rows = gw.stack.api(
            "GET", "/api/activity/calls", params={"app": APP, "tool": "delete_ticket"}
        ).json()["items"]
        return {r["result"]: r for r in rows if r["person"]}

    rows = await eventually(lambda: _both(logged))
    # MCPGW_LOG_PEOPLE defaults to hash: a keyed hash, never the person's ID.
    ada_sub = _claims(ada)["sub"]
    for row in rows.values():
        assert re.fullmatch(r"[0-9a-f]{24}", row["person"])
        assert ada_sub not in row["person"]
    assert rows["ok"]["person"] != rows["not_allowed"]["person"]  # two people, two labels
    assert ada_sub not in gw.stack.output()


async def _both(logged):
    rows = await logged()
    return rows if {"ok", "not_allowed"} <= rows.keys() else None


def _claims(token: str) -> dict:
    import base64
    import json

    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


# -- refused tokens -------------------------------------------------------------------------


async def test_unknown_client_is_refused_listed_and_added_with_one_click(gw, keycloak):
    token = keycloak.app_token("unknown-bot")
    assert ping(gw.stack.mcp(), token) == 401
    assert ping(gw.stack.mcp(1), token) == 401
    await eventually(lambda: _ok("unknown-bot" in unknown(gw)))
    listed = gw.stack.api("GET", "/api/unknown-clients").json()
    assert all(c["issuer"] == keycloak.issuer("acme") for c in listed)
    # One click on the Apps page: add it to an app.
    gw.stack.add_app("bot", [{"server": "tickets", "tools": ["search_tickets"]}])
    r = gw.stack.api("POST", "/api/apps/bot/clients", json={"client_id": "unknown-bot"})
    assert r.status_code == 201, r.text
    assert "unknown-bot" not in unknown(gw)
    await until_accepted(gw, token)
    assert await names(gw.stack.mcp(1), token) == {"tickets_search_tickets"}
    # A client ID belongs to one app only.
    again = gw.stack.api("POST", f"/api/apps/{APP}/clients", json={"client_id": "unknown-bot"})
    assert again.status_code == 409
    # Removing it refuses its tokens again within seconds.
    row = next(
        c
        for c in gw.stack.api("GET", "/api/apps/bot").json()["clients"]
        if c["client_id"] == "unknown-bot"
    )
    assert gw.stack.api("DELETE", f"/api/apps/bot/clients/{row['id']}").status_code == 200
    await eventually(lambda: _ok(ping(gw.stack.mcp(1), token) == 401))


async def test_wrong_audience_and_other_issuer_are_refused_and_not_listed(gw, keycloak):
    wrong_audience = keycloak.app_token("wrong-audience")
    other_issuer = keycloak.app_token(realm="other")  # same client ID, secret and audience
    for token in (wrong_audience, other_issuer):
        for copy in (0, 1):
            assert ping(gw.stack.mcp(copy), token) == 401
    await asyncio.sleep(1.5)  # a flush of the call log
    # Only checked tokens are listed, so a stranger can't fill the list.
    assert "wrong-audience" not in unknown(gw)


async def test_app_key_still_works_and_is_not_a_token(gw, keycloak):
    assert await names(gw.stack.mcp(), gw.key) == EVERYONE
    # A key with a company token's shape, and a token with a key's prefix, both fail.
    token = keycloak.app_token()
    assert ping(gw.stack.mcp(), "mgw_" + token) == 401
    assert ping(gw.stack.mcp(), gw.key + "." + token.split(".", 1)[1]) == 401


async def test_company_token_never_works_on_admin_api(gw, keycloak):
    url = gw.stack.url()
    for token in (keycloak.app_token(), keycloak.person_token("ada")):
        assert ping(gw.stack.mcp(), token) == 200  # a real token that works on /mcp
        headers = {"Authorization": f"Bearer {token}", "x-mcpgw-csrf": "1"}
        for path in ("/api/apps", "/api/servers", "/api/unknown-clients"):
            assert httpx2.get(url + path, headers=headers).status_code == 401
        r = httpx2.post(url + "/api/apps", json={"name": "evil", "rules": []}, headers=headers)
        assert r.status_code == 401
        # Nor on the pipeline endpoints, where only admin keys work; not even with
        # the admin-key prefix in front of it.
        for bearer in (token, "mgwa_" + token):
            headers = {"Authorization": f"Bearer {bearer}"}
            for method, path in (
                ("GET", "/api/whoami"),
                ("GET", "/api/export"),
                ("POST", "/api/apply?dry_run=true"),
                ("POST", "/api/propose"),
            ):
                r = httpx2.request(method, url + path, json={"source": "x"}, headers=headers)
                # 401, or 403 for a change without the UI's CSRF header: never let in.
                assert r.status_code in (401, 403), (method, path, r.text)


async def test_rules_api_keeps_groups_and_refuses_an_empty_list(gw):
    stored = gw.stack.api("GET", f"/api/apps/{APP}").json()["rules"]
    assert sorted(
        (r["tools"] if isinstance(r["tools"], str) else ",".join(r["tools"]), r.get("groups"))
        for r in stored
    ) == [
        ("all-approved", ["/staff"]),
        ("delete_ticket", ["/support-leads"]),
        ("get_ticket,search_tickets", None),
    ]
    # "Only for these groups" with no group must not quietly mean everyone.
    r = gw.stack.api("PUT", "/api/apps/short/rules", json=[{"server": "tickets", "groups": []}])
    assert r.status_code == 422
    assert "at least one group" in r.text


async def test_older_copies_leave_groups_rules_out(gw, pg):
    db = gw.stack.db_url.rsplit("/", 1)[1]
    stored = pg.sql("SELECT min_format, groups IS NOT NULL FROM rule ORDER BY 1", db).splitlines()
    assert "3|t" in stored and all(line in ("1|f", "3|t") for line in stored)
    assert CODE_FORMAT == 3
    settings = Settings(database_url=gw.stack.db_url, encryption_keys_file=gw.stack.keys_file)
    engine = create_async_engine(settings.sqlalchemy_url)
    vault = Vault.from_file(gw.stack.keys_file)
    try:
        async with engine.connect() as conn:
            old = await load(conn, vault, code_format=2)
        async with engine.connect() as conn:
            new = await load(conn, vault)
    finally:
        await engine.dispose()

    def app(snapshot):
        return next(a for a in snapshot.apps.values() if a.name == APP)

    assert [r.groups for r in app(old).rules] == [None]
    assert sorted(str(sorted(r.groups or [])) for r in app(new).rules) == [
        "['/staff']",
        "['/support-leads']",
        "[]",
    ]


async def test_expired_token_is_refused(gw, keycloak):
    fresh = keycloak.app_token("short-lived")
    assert ping(gw.stack.mcp(), fresh) == 200  # the same client, before it expires
    wait = gw.expires_at + LEEWAY_S + 2 - time.time()
    if wait > 0:
        await asyncio.sleep(wait)
    for copy in (0, 1):
        assert ping(gw.stack.mcp(copy), gw.expiring) == 401
