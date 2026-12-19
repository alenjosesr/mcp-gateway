"""Company login for the console, against a real Keycloak (ADR sections 10 and 15).

The whole authorization-code flow runs without a browser: httpx follows the
gateway's redirect to Keycloak, posts Keycloak's own login form, and brings
the code back to the gateway's callback. People in the test realm:
``carol`` is in ``/console-admins``, ``dave`` in ``/console-viewers``, and
``bob`` in neither.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
import uuid
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import httpx2
import pytest

from mcpgw.console_login import ConsoleLogin, LoginRefused
from mcpgw.crypto import Vault
from mcpgw.gateway.calllog import person_label
from mcpgw.settings import Settings
from tests.conftest import LOGS
from tests.helpers import PASSWORD, Stack, eventually, free_port, tickets_body
from tests.keycloak import AUDIENCE, Keycloak

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: Routes that change nothing although they aren't GETs (see tests/unit/test_routes.py).
NOT_CHANGES = {("post", "/api/try")}
#: Pipeline routes take only an admin key, never a UI session (see tests/unit/test_routes.py).
PIPELINE = {("post", "/api/apply"), ("post", "/api/propose")}


@pytest.fixture(scope="module")
def keycloak():
    """Keycloak with the test realms; removed with its volumes even when a test fails."""
    kc = Keycloak()
    yield kc
    kc.close()


def console_env(kc: Keycloak, issuer: str | None = None) -> dict[str, str]:
    return {
        "MCPGW_OIDC_ISSUER": issuer or kc.issuer("acme"),
        "MCPGW_OIDC_AUDIENCE": AUDIENCE,
        "MCPGW_OIDC_PRESET": "keycloak",
        "MCPGW_UI_OIDC_CLIENT_ID": "console",
        "MCPGW_UI_OIDC_CLIENT_SECRET": kc.secret,
        "MCPGW_UI_OIDC_NAME": "Acme",
        "MCPGW_ADMIN_GROUPS": "/console-admins",
        "MCPGW_VIEWER_GROUPS": "/console-viewers",
    }


@pytest.fixture(scope="module")
def gw(pg, samples, keycloak):
    """One copy with company login for the console, the tickets server and one app."""
    stack = Stack(pg, LOGS / "test_console_login", extra_env=console_env(keycloak)).start(copies=1)
    try:
        stack.add_server(tickets_body(samples))
        stack.add_app("support-assistant", [{"server": "tickets", "tools": "all-approved"}])
        yield SimpleNamespace(stack=stack, kc=keycloak, db=stack.db_url.rsplit("/", 1)[1])
    finally:
        stack.stop()


def browser(gw) -> httpx2.Client:
    """A fresh cookie jar, sending the header every change needs."""
    return httpx2.Client(base_url=gw.stack.url(), headers={"x-mcpgw-csrf": "1"}, timeout=30)


def start(client: httpx2.Client) -> str:
    """Ask the gateway to start a company login; returns where it sends the browser."""
    r = client.get("/api/auth/oidc/start")
    assert r.status_code == 303, r.text
    assert "mcpgw_login" in client.cookies
    return r.headers["location"]


def sign_in(gw, username: str, *, change_authorization=None, change_callback=None):
    """The whole flow for one person. Returns (client, the callback's answer, callback URL)."""
    client = browser(gw)
    authorization = start(client)
    if change_authorization:
        authorization = change_authorization(authorization)
    callback = gw.kc.sign_in(client, authorization, username)
    if change_callback:
        callback = change_callback(callback)
    return client, client.get(callback), callback


def with_param(url: str, **params) -> str:
    parts = urlsplit(url)
    query = {k: v[0] for k, v in parse_qs(parts.query).items()} | params
    return urlunsplit(parts._replace(query=urlencode(query)))


def refused_with(answer: httpx2.Response, code: str) -> bool:
    return answer.status_code == 303 and answer.headers["location"] == f"/login?error={code}"


def sessions(gw) -> int:
    return int(gw.stack.pg.sql("SELECT count(*) FROM ui_session", gw.db))


# -- who gets in, and as what ----------------------------------------------------------------


async def test_admin_signs_in_with_the_company_login(gw):
    client, answer, _ = sign_in(gw, "carol")
    assert answer.status_code == 303 and answer.headers["location"] == "/"
    cookie = answer.headers["set-cookie"].lower()
    assert "mcpgw_session=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert "mcpgw_login" not in client.cookies  # the flow cookie is gone
    state = client.get("/api/auth/state").json()
    # The name is the login name and the fixed subject, which the login chose.
    carol = state["user"]
    assert re.fullmatch(r"carol \([0-9a-f-]{36}\)", carol), carol
    assert state == {
        "setup_needed": False,
        "user": carol,
        "display_name": "Carol Test",
        "role": "admin",
        "method": "oidc",
        "company_login": "Acme",
    }
    r = client.post("/api/settings/hosts", json={"host": "carol.example.com", "kind": "public"})
    assert r.status_code == 201, r.text
    changes = client.get("/api/activity/changes").json()
    assert any(c["actor"] == carol and c["name"] == "carol.example.com" for c in changes)


async def test_viewer_reads_everything_and_changes_nothing(gw):
    client, answer, _ = sign_in(gw, "dave")
    assert answer.status_code == 303 and answer.headers["location"] == "/"
    assert client.get("/api/auth/state").json()["role"] == "viewer"
    for path in (
        "/api/overview",
        "/api/servers",
        "/api/servers/tickets",
        "/api/approvals",
        "/api/tools",
        "/api/apps",
        "/api/apps/support-assistant",
        "/api/sign-ins",
        "/api/activity/changes",
        "/api/settings",
        "/api/notifications",
        "/api/unknown-clients",
    ):
        assert client.get(path).status_code == 200, path
    r = client.post("/api/try", json={"app": "support-assistant", "tool": "tickets_get_ticket"})
    assert r.status_code == 200 and r.json()["allowed"]

    # Every changing route of the running gateway, from its own API description.
    spec = gw.stack.api("GET", "/api/openapi.json").json()
    tried = 0
    for path, operations in spec["paths"].items():
        for method in operations:
            if method == "get" or path.startswith("/api/auth/") or (method, path) in NOT_CHANGES:
                continue
            url = path.replace("{definition_id}", str(uuid.uuid4()))
            url = url.replace("{name}", "support-assistant" if "/apps/" in path else "tickets")
            for param in ("{key_id}", "{client_row}", "{host}"):
                url = url.replace(param, "x")
            r = client.request(method.upper(), url, json={})
            if (method, path) in PIPELINE:
                assert r.status_code == 401, f"{method.upper()} {path}: {r.status_code} {r.text}"
                assert "needs an admin key" in r.json()["detail"]
                continue
            assert r.status_code == 403, f"{method.upper()} {path}: {r.status_code} {r.text}"
            assert "Viewers can't change this" in r.json()["detail"]
            tried += 1
    assert tried >= 25
    # Nothing a viewer tried has changed anything.
    assert gw.stack.api("GET", "/api/apps/support-assistant").status_code == 200
    assert gw.stack.api("GET", "/api/servers/tickets").json()["state"] == "on"


async def test_only_company_admins_run_tools_and_the_log_names_them(gw):
    """Try it runs are for admins: a viewer gets 403; an admin's run is logged as them."""
    body = {"app": "support-assistant", "tool": "tickets_get_ticket", "arguments": {"number": 2}}
    body["confirm"] = body["tool"]
    dave, _, _ = sign_in(gw, "dave")
    r = dave.post("/api/try/run", json=body)
    assert r.status_code == 403, r.text
    assert "Viewers can't change this" in r.json()["detail"]
    assert not any(c["action"] == "run-tool" for c in dave.get("/api/activity/changes").json())

    carol, _, _ = sign_in(gw, "carol")
    r = carol.post("/api/try/run", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["result"] == "ok"
    call_id = r.json()["call_id"]

    async def row():
        rows = carol.get(f"/api/activity/calls?call={call_id}").json()["items"]
        return rows[0] if rows else None

    logged = await eventually(row)
    name = carol.get("/api/auth/state").json()["user"]
    assert name.startswith("carol (")
    # The person is the company admin's login name, named as MCPGW_LOG_PEOPLE
    # says: by default a keyed hash, never the name itself.
    key = Vault.from_file(gw.stack.keys_file).derive("log-people")[0]
    assert (logged["via"], logged["person"]) == ("try_it", person_label(name, "hash", key))
    changes = carol.get("/api/activity/changes").json()
    entry = next(c for c in changes if c["action"] == "run-tool")
    assert (entry["actor"], entry["after"]["call_id"]) == (name, call_id)


async def test_no_access_gets_a_friendly_page_and_no_session(gw):
    before = sessions(gw)
    client, answer, _ = sign_in(gw, "bob")
    assert refused_with(answer, "no-access")
    assert "mcpgw_session" not in client.cookies
    assert sessions(gw) == before
    assert client.get("/api/auth/state").json()["user"] is None
    assert client.get("/api/servers").status_code == 401
    assert re.search(r"bob \([0-9a-f-]{36}\) is in no admin or viewer group", gw.stack.output())


# -- the flow refuses what isn't this browser's sign-in --------------------------------------


async def test_wrong_state_is_refused(gw):
    before = sessions(gw)
    client, answer, _ = sign_in(gw, "carol", change_callback=lambda u: with_param(u, state="x"))
    assert refused_with(answer, "state")
    assert "mcpgw_session" not in client.cookies and sessions(gw) == before


async def test_another_browsers_callback_is_refused(gw):
    """An attacker's own code and state, sent to the victim's browser (login CSRF)."""
    attacker = browser(gw)
    callback = gw.kc.sign_in(attacker, start(attacker), "carol")
    victim = browser(gw)
    start(victim)  # the victim has a sign-in of their own going
    assert refused_with(victim.get(callback), "state")
    assert refused_with(browser(gw).get(callback), "expired")  # no sign-in at all


async def test_replayed_code_is_refused(gw):
    client = browser(gw)
    callback = gw.kc.sign_in(client, start(client), "carol")
    flow = client.cookies["mcpgw_login"]
    assert client.get(callback).headers["location"] == "/"
    # The same code and the same flow cookie again, as someone who copied both.
    before = sessions(gw)
    replay = browser(gw).get(callback, headers={"Cookie": f"mcpgw_login={flow}"})
    assert refused_with(replay, "exchange"), replay.headers.get("location")
    assert sessions(gw) == before


async def test_wrong_nonce_is_refused(gw):
    """The login puts the nonce it was sent into the ID token; one we didn't make is refused."""
    before = sessions(gw)
    _, answer, _ = sign_in(
        gw, "carol", change_authorization=lambda u: with_param(u, nonce="not-this-sign-in")
    )
    assert refused_with(answer, "token")
    assert sessions(gw) == before
    assert "nonce isn't this sign-in's" in gw.stack.output()


async def test_expired_id_token_is_refused(gw):
    """A real ID token from Keycloak, checked an hour later; the same flow on time passes.

    Keycloak can't be asked for an ID token that is already expired, and the
    gateway checks it the moment it arrives, so the clock moves instead, in
    this process, on the same ``ConsoleLogin`` code the callback runs.
    """
    settings = Settings(
        database_url=gw.stack.db_url,
        encryption_keys_file=gw.stack.keys_file,
        public_url=gw.stack.url(),
        **{k.removeprefix("MCPGW_").lower(): v for k, v in console_env(gw.kc).items()},
    )
    vault = Vault.from_file(gw.stack.keys_file)

    async def flow(console: ConsoleLogin):
        url, cookie = await console.start()
        callback = gw.kc.sign_in(browser(gw), url, "carol")
        params = {k: v[0] for k, v in parse_qs(urlsplit(callback).query).items()}
        return await console.finish(params, cookie)

    assert (await flow(ConsoleLogin(settings, vault))).role == "admin"
    with pytest.raises(LoginRefused) as refused:
        await flow(ConsoleLogin(settings, vault, now=lambda: time.time() + 3600))
    assert refused.value.code == "token"


# -- what each credential works on ------------------------------------------------------------


async def test_tokens_made_for_mcp_never_work_on_the_admin_api(gw):
    # carol is an admin of the console, but these are her company tokens, not a session.
    tokens = [gw.kc.person_token("carol"), gw.kc.app_token()]
    key = gw.stack.add_app("bystander", [{"server": "tickets", "tools": "all-approved"}])
    for token in [*tokens, key]:
        headers = {"Authorization": f"Bearer {token}", "x-mcpgw-csrf": "1"}
        for path in ("/api/servers", "/api/apps", "/api/settings"):
            assert httpx2.get(gw.stack.url() + path, headers=headers).status_code == 401
        r = httpx2.post(
            gw.stack.url() + "/api/apps", json={"name": "evil", "rules": []}, headers=headers
        )
        assert r.status_code == 401
        assert (
            httpx2.get(gw.stack.url() + "/api/auth/state", headers=headers).json()["user"] is None
        )


async def test_the_console_session_never_works_on_mcp(gw):
    client, _, _ = sign_in(gw, "carol")
    session = client.cookies["mcpgw_session"]
    r = httpx2.post(
        gw.stack.mcp() + "/",
        cookies={"mcpgw_session": session},
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert r.status_code == 401
    # Nor as a bearer token.
    r = httpx2.post(
        gw.stack.mcp() + "/",
        headers={
            "Authorization": f"Bearer {session}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert r.status_code == 401


async def test_local_admin_still_works_beside_the_company_login(gw):
    state = gw.stack.api("GET", "/api/auth/state").json()
    assert (state["user"], state["role"], state["method"]) == ("admin", "admin", "password")
    assert state["company_login"] == "Acme"
    settings = gw.stack.api("GET", "/api/settings").json()["runtime"]["company_login"]
    assert settings["console"] and settings["answers"] is True
    assert settings["admin_groups"] == ["/console-admins"]
    assert "secret" not in str(settings).lower()


# -- side by side with 1.1 copies (a rolling upgrade or a rollback) --------------------------


def lookup_1_1(gw, cookie: str) -> int:
    """Rows a 1.1 copy finds for a cookie: 1.1's ``session_user`` looks up the plain
    SHA-256 of the cookie and takes any live row as the admin. Copied here on purpose,
    because 1.1 can't change."""
    id_hash = hashlib.sha256(cookie.encode()).hexdigest()
    query = f"SELECT count(*) FROM ui_session WHERE id_hash = '{id_hash}'"  # noqa: S608 - hex
    return int(gw.stack.pg.sql(query, gw.db))


async def test_a_1_1_copy_never_finds_a_release_2_session(gw):
    viewer, _, _ = sign_in(gw, "dave")
    cookie = viewer.cookies["mcpgw_session"]
    assert viewer.get("/api/auth/state").json()["role"] == "viewer"  # works on this copy
    # On a 1.1 copy the viewer is logged out, not the admin.
    assert lookup_1_1(gw, cookie) == 0
    # The same for every new session, the local admin's too.
    admin = browser(gw)
    r = admin.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
    assert r.status_code == 200, r.text
    assert admin.get("/api/servers").status_code == 200
    assert lookup_1_1(gw, admin.cookies["mcpgw_session"]) == 0


async def test_a_session_a_1_1_copy_made_keeps_working(gw):
    token = secrets.token_urlsafe(32)
    id_hash = hashlib.sha256(token.encode()).hexdigest()
    gw.stack.pg.sql(  # the columns 1.1 writes; the rest take their defaults
        "INSERT INTO ui_session (id_hash, username, expires_at) "  # noqa: S608 - hex
        f"VALUES ('{id_hash}', 'admin', now() + interval '1 hour')",
        gw.db,
    )
    client = browser(gw)
    client.cookies.set("mcpgw_session", token)
    state = client.get("/api/auth/state").json()
    assert (state["user"], state["role"], state["method"]) == ("admin", "admin", "password")
    assert client.post("/api/auth/logout").json()["ok"]
    assert lookup_1_1(gw, token) == 0  # logging out ends it


async def test_logout_ends_the_session_and_offers_the_logins_logout(gw):
    client, _, _ = sign_in(gw, "carol")
    out = client.post("/api/auth/logout").json()
    assert out["ok"]
    url = urlsplit(out["logout_url"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == (
        f"{gw.kc.issuer('acme')}/protocol/openid-connect/logout"
    )
    assert parse_qs(url.query) == {
        "client_id": ["console"],
        "post_logout_redirect_uri": [f"{gw.stack.url()}/login"],
    }
    assert client.get("/api/servers").status_code == 401
    # Keycloak accepts the address (an unknown one gets a 400 error page): it sends
    # the browser back to our login page, or first asks to confirm.
    page = client.get(out["logout_url"])
    assert page.status_code in (200, 302), page.text[:300]
    if page.status_code == 302:
        assert page.headers["location"] == f"{gw.stack.url()}/login"
    assert "Invalid redirect uri" not in page.text
    # The local admin's logout offers nothing.
    admin = browser(gw)
    admin.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
    assert admin.post("/api/auth/logout").json() == {"ok": True, "logout_url": None}


async def test_changing_the_admin_groups_ends_company_sessions(gw):
    """Last in this module: it restarts the copy with other role settings."""
    carol, _, _ = sign_in(gw, "carol")
    assert carol.get("/api/servers").status_code == 200
    copy = gw.stack.copies[0]
    copy.env["MCPGW_ADMIN_GROUPS"] = "/console-admins,/platform"
    gw.stack.restart_copy(0)
    assert carol.get("/api/servers").status_code == 401
    assert carol.get("/api/auth/state").json()["user"] is None
    assert gw.stack.api("GET", "/api/servers").status_code == 200  # the local admin stays
    again, answer, _ = sign_in(gw, "carol")
    assert answer.headers["location"] == "/" and again.get("/api/servers").status_code == 200


# -- the company login is down -----------------------------------------------------------------


async def test_local_admin_works_while_the_company_login_is_down(pg, keycloak):
    dead = f"http://127.0.0.1:{free_port()}/realms/acme"
    stack = Stack(
        pg, LOGS / "test_console_login_down", extra_env=console_env(keycloak, issuer=dead)
    ).start(copies=1)  # logs in as the local admin, like every stack
    try:
        assert stack.api("GET", "/api/servers").status_code == 200
        state = stack.api("GET", "/api/auth/state").json()
        assert (state["method"], state["company_login"]) == ("password", "Acme")
        client = httpx2.Client(base_url=stack.url(), timeout=30)
        r = client.get("/api/auth/oidc/start")
        assert refused_with(r, "unavailable")
        assert "mcpgw_login" not in client.cookies
        status = stack.api("GET", "/api/settings").json()["runtime"]["company_login"]
        assert status["console"] and status["answers"] is False
    finally:
        stack.stop()
