"""Company login for the console: the flow cookie, PKCE, the ID token checks and roles.

A fake login over ``httpx2.MockTransport`` signs ID tokens with our own key,
so every check can be broken one at a time. The same flow against a real
Keycloak is in ``tests/integration/test_console_login.py``.
"""

from __future__ import annotations

import base64
import hashlib
import time
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey
from pydantic import ValidationError

from mcpgw.console_login import (
    CALLBACK,
    ConsoleLogin,
    Flow,
    LoginRefused,
    pkce_challenge,
    role_for,
    roles_digest,
)
from mcpgw.crypto import Vault
from mcpgw.oidc import LEEWAY_S, Discovery
from mcpgw.settings import Settings

ISS = "https://sso.example.com/realms/acme"
CLIENT = "console"
SECRET = "test-only-console-secret"


class FakeLogin:
    """Discovery, keys, a token endpoint and userinfo, all in memory."""

    def __init__(self):
        self.key = RSAKey.generate_key(2048, {"kid": "k1", "use": "sig"}, private=True)
        self.claims: dict = {}
        self.userinfo: dict | None = None
        self.token_status = 200
        self.auth_methods: list[str] | None = None
        self.requests: list[httpx2.Request] = []
        self.answer = True

    def metadata(self) -> dict:
        data = {
            "issuer": ISS,
            "jwks_uri": f"{ISS}/certs",
            "authorization_endpoint": f"{ISS}/auth",
            "token_endpoint": f"{ISS}/token",
            "userinfo_endpoint": f"{ISS}/userinfo",
            "end_session_endpoint": f"{ISS}/logout",
        }
        if self.auth_methods is not None:
            data["token_endpoint_auth_methods_supported"] = self.auth_methods
        return data

    def id_token(self, **claims) -> str:
        now = int(time.time())
        body = {
            "iss": ISS,
            "aud": CLIENT,
            "azp": CLIENT,
            "exp": now + 300,
            "iat": now,
            "sub": "u-1",
            "preferred_username": "carol",
            "name": "Carol Test",
            "groups": ["/console-admins"],
            **claims,
        }
        body = {k: v for k, v in body.items() if v is not None}
        return jwt.encode({"alg": "RS256", "kid": "k1"}, body, self.key, algorithms=["RS256"])

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not self.answer:
            raise httpx2.ConnectError("refused", request=request)
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx2.Response(200, json=self.metadata())
        if path.endswith("/certs"):
            return httpx2.Response(200, json={"keys": [self.key.as_dict(private=False)]})
        if path.endswith("/token"):
            if self.token_status != 200:
                return httpx2.Response(
                    self.token_status,
                    json={"error": "invalid_grant", "error_description": "Code not valid"},
                )
            return httpx2.Response(
                200, json={"id_token": self.id_token(**self.claims), "access_token": "at-1"}
            )
        if path.endswith("/userinfo"):
            assert request.headers["authorization"] == "Bearer at-1"
            return httpx2.Response(200, json=self.userinfo or {})
        return httpx2.Response(404)

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handler))


def settings(tmp_path, **extra) -> Settings:
    keys = tmp_path / "keys"
    if not keys.exists():
        keys.write_text(Vault.new_key() + "\n")
    values = {
        "database_url": "postgresql://x@127.0.0.1/x",
        "encryption_keys_file": keys,
        "public_url": "https://gw.example.com",
        "oidc_issuer": ISS,
        "oidc_preset": "keycloak",
        "ui_oidc_client_id": CLIENT,
        "ui_oidc_client_secret": SECRET,
        "admin_groups": ["/console-admins"],
        "viewer_groups": ["/console-viewers"],
    }
    return Settings(**{**values, **extra})


@pytest.fixture
def login():
    return FakeLogin()


def make(tmp_path, login, now=time.time, **extra) -> ConsoleLogin:
    s = settings(tmp_path, **extra)
    return ConsoleLogin(
        s,
        Vault.from_file(s.encryption_keys_file),
        discovery=Discovery(ISS, client=login.client),
        now=now,
    )


async def begin(console: ConsoleLogin) -> tuple[dict, str]:
    url, cookie = await console.start()
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}, cookie


async def finish(console: ConsoleLogin, login: FakeLogin, **claims):
    """Start, have the fake login sign an ID token with the flow's nonce, and finish."""
    query, cookie = await begin(console)
    login.claims = {"nonce": query["nonce"], **claims}
    return await console.finish({"code": "c-1", "state": query["state"], "iss": ISS}, cookie)


# -- step 1: the authorization request ------------------------------------------------------


async def test_start_asks_for_a_code_with_pkce_s256_state_and_nonce(tmp_path, login):
    console = make(tmp_path, login)
    url, cookie = await console.start()
    assert url.startswith(f"{ISS}/auth?")
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    flow = console.unseal(cookie)
    assert flow is not None
    assert query["response_type"] == "code"
    assert query["client_id"] == CLIENT
    assert query["redirect_uri"] == f"https://gw.example.com{CALLBACK}"
    assert query["scope"] == "openid profile email"
    assert query["state"] == flow.state and query["nonce"] == flow.nonce
    assert query["code_challenge_method"] == "S256"
    assert query["code_challenge"] == pkce_challenge(flow.verifier)
    assert flow.verifier not in url  # only the challenge leaves
    assert 43 <= len(flow.verifier) <= 128
    # Every sign-in gets new values.
    _, other = await console.start()
    assert console.unseal(other).state != flow.state


def test_pkce_challenge_is_rfc7636_appendix_b():
    assert (
        pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
        == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )


def test_flow_cookie_is_sealed_and_short_lived(tmp_path, login, monkeypatch):
    console = make(tmp_path, login)
    sealed = console.seal(Flow("s", "n", "v"))
    assert "s" not in sealed.split(".") and b'"s"' not in base64.urlsafe_b64decode(sealed + "==")
    assert console.unseal(sealed) == Flow("s", "n", "v")
    assert console.unseal(sealed[:-4] + "AAAA") is None  # changed
    assert console.unseal("") is None and console.unseal(None) is None
    # Sealed by another installation (another encryption key).
    (tmp_path / "other").mkdir()
    assert make(tmp_path / "other", login).unseal(sealed) is None
    # Older than FLOW_S.
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 601)
    assert console.unseal(sealed) is None


async def test_unreachable_login_sends_people_back_with_a_reason(tmp_path, login):
    login.answer = False
    with pytest.raises(LoginRefused) as refused:
        await make(tmp_path, login).start()
    assert refused.value.code == "unavailable"


# -- step 2: the callback ---------------------------------------------------------------------


async def test_admin_signs_in_and_the_code_is_exchanged_with_the_verifier(tmp_path, login):
    console = make(tmp_path, login)
    query, cookie = await begin(console)
    login.claims = {"nonce": query["nonce"]}
    person = await console.finish({"code": "c-1", "state": query["state"]}, cookie)
    assert (person.username, person.display_name, person.role) == (
        "carol (u-1)",
        "Carol Test",
        "admin",
    )
    exchange = next(r for r in login.requests if r.url.path.endswith("/token"))
    form = parse_qs(exchange.content.decode())
    assert form["grant_type"] == ["authorization_code"] and form["code"] == ["c-1"]
    assert form["redirect_uri"] == [f"https://gw.example.com{CALLBACK}"]
    # The verifier sent is the one whose challenge went to the login (RFC 7636 4.6).
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(form["code_verifier"][0].encode()).digest()
    ).rstrip(b"=")
    assert challenge.decode() == query["code_challenge"]
    assert "client_secret" not in form  # client_secret_basic, the default
    user, _, secret = (
        base64.b64decode(exchange.headers["authorization"].removeprefix("Basic ")).decode()
    ).partition(":")
    assert (user, secret) == (CLIENT, SECRET)


async def test_client_secret_post_only_when_basic_isnt_offered(tmp_path, login):
    login.auth_methods = ["client_secret_post", "private_key_jwt"]
    await finish(make(tmp_path, login), login)
    exchange = next(r for r in login.requests if r.url.path.endswith("/token"))
    assert parse_qs(exchange.content.decode())["client_secret"] == [SECRET]
    assert "authorization" not in exchange.headers


async def test_public_client_sends_no_secret(tmp_path, login):
    await finish(make(tmp_path, login, ui_oidc_client_secret=None), login)
    exchange = next(r for r in login.requests if r.url.path.endswith("/token"))
    assert "client_secret" not in exchange.content.decode()
    assert "authorization" not in exchange.headers


async def test_viewer_and_no_access(tmp_path, login):
    console = make(tmp_path, login)
    assert (await finish(console, login, groups=["/console-viewers"])).role == "viewer"
    assert (await finish(console, login, groups=["/console-viewers", "/console-admins"])).role == (
        "admin"
    )
    for groups in (["/staff"], [], None):
        with pytest.raises(LoginRefused) as refused:
            await finish(console, login, groups=groups)
        assert refused.value.code == "no-access"


async def test_wrong_state_missing_cookie_and_login_errors_are_refused(tmp_path, login):
    console = make(tmp_path, login)
    query, cookie = await begin(console)
    cases = [
        ({"code": "c", "state": query["state"] + "x"}, cookie, "state"),
        ({"code": "c", "state": query["state"]}, None, "expired"),
        ({"code": "c", "state": query["state"]}, cookie[:-6] + "AAAAAA", "expired"),
        ({"code": "c", "state": query["state"], "iss": "https://evil.test"}, cookie, "state"),
        ({"state": query["state"]}, cookie, "state"),
        ({"error": "access_denied", "state": query["state"]}, cookie, "refused"),
    ]
    for params, jar, code in cases:
        with pytest.raises(LoginRefused) as refused:
            await console.finish(params, jar)
        assert refused.value.code == code, params
    assert not any(r.url.path.endswith("/token") for r in login.requests)  # never exchanged


async def test_refused_code_is_refused(tmp_path, login):
    login.token_status = 400
    with pytest.raises(LoginRefused) as refused:
        await finish(make(tmp_path, login), login)
    assert refused.value.code == "exchange"
    assert "Code not valid" not in str(refused.value)  # free text from the login stays out


@pytest.mark.parametrize(
    "claims",
    [
        {"nonce": "another-sign-in"},
        {"nonce": None},
        {"aud": "another-client"},
        {"aud": ["another-client", "x"]},
        {"azp": "another-client"},
        {"iss": "https://evil.example.com/realms/acme"},
        {"exp": int(time.time()) - LEEWAY_S - 5},
        {"exp": None},
        {"sub": None},
    ],
)
async def test_id_token_checks(tmp_path, login, claims):
    with pytest.raises(LoginRefused) as refused:
        await finish(make(tmp_path, login), login, **claims)
    assert refused.value.code == "token"


async def test_expired_by_the_clock(tmp_path, login):
    console = make(tmp_path, login, now=lambda: time.time() + 3600)
    with pytest.raises(LoginRefused) as refused:
        await finish(console, login)
    assert refused.value.code == "token"


async def test_signed_by_a_stranger(tmp_path, login):
    console = make(tmp_path, login)
    query, _ = await begin(console)  # the real keys are read now
    real = login.key
    login.key = RSAKey.generate_key(2048, {"kid": "k1"}, private=True)  # same kid, other key
    token = login.id_token(nonce=query["nonce"])
    login.key = real
    with pytest.raises(LoginRefused) as refused:
        await console.check_id_token(token, query["nonce"])
    assert refused.value.code == "token"


async def test_audience_list_with_our_client_is_fine(tmp_path, login):
    assert await finish(make(tmp_path, login), login, aud=[CLIENT, "account"])


async def test_groups_from_userinfo_when_the_id_token_has_none(tmp_path, login):
    console = make(tmp_path, login)
    login.userinfo = {"sub": "u-1", "groups": ["/console-viewers"]}
    assert (await finish(console, login, groups=None)).role == "viewer"
    # Userinfo about someone else gives no groups.
    login.userinfo = {"sub": "someone-else", "groups": ["/console-admins"]}
    with pytest.raises(LoginRefused) as refused:
        await finish(console, login, groups=None)
    assert refused.value.code == "no-access"
    # Groups in the ID token win; userinfo isn't asked.
    login.requests.clear()
    login.userinfo = {"sub": "u-1", "groups": ["/console-admins"]}
    assert (await finish(console, login, groups=["/console-viewers"])).role == "viewer"
    assert not any(r.url.path.endswith("/userinfo") for r in login.requests)


async def test_a_company_user_called_admin_is_not_the_local_admin(tmp_path, login):
    person = await finish(make(tmp_path, login), login, preferred_username="admin")
    assert person.username == "admin (u-1)"
    for sub, label in (("admin", None), ("Admin", None), ("admin", "admin")):
        bare = await finish(make(tmp_path, login), login, sub=sub, preferred_username=label)
        assert bare.username == f"{sub} (company login)"


async def test_the_name_always_carries_the_fixed_subject(tmp_path, login):
    console = make(tmp_path, login)
    carol = await finish(console, login)
    assert (carol.username, carol.display_name) == ("carol (u-1)", "Carol Test")
    # Someone who renames themselves "carol" is still told apart in the change log.
    other = await finish(console, login, sub="u-2")
    assert other.username == "carol (u-2)" != carol.username
    # An email counts only when the provider says it is verified.
    unverified = await finish(console, login, preferred_username=None, email="ceo@corp.example")
    assert unverified.username == "u-1"
    verified = await finish(
        console, login, preferred_username=None, email="dan@corp.example", email_verified=True
    )
    assert verified.username == "dan@corp.example (u-1)"
    # A label that fills the column is cut, never the subject.
    long = await finish(console, login, preferred_username="n" * 500)
    assert long.username.endswith(" (u-1)") and len(long.username) <= 200


async def test_a_long_subject_fits_the_session_and_the_change_log(tmp_path, login):
    console = make(tmp_path, login)
    short = await finish(console, login, preferred_username=None, email=None, sub="u-42")
    assert short.username == "u-42"
    long = "x" * 500
    person = await finish(console, login, preferred_username=None, email=None, sub=long)
    assert person.username == "sub:" + hashlib.sha256(long.encode()).hexdigest()[:40]
    assert len(person.username) <= 200 and len(person.display_name) <= 200
    # Two long subjects that start alike are still two people.
    other = await finish(console, login, preferred_username=None, email=None, sub=long + "y")
    assert other.username != person.username


async def test_logout_url(tmp_path, login):
    console = make(tmp_path, login)
    assert console.logout_url() is None  # nothing read yet
    await console.start()
    url = console.logout_url()
    query = parse_qs(urlsplit(url).query)
    assert url.startswith(f"{ISS}/logout?")
    assert query == {
        "client_id": [CLIENT],
        "post_logout_redirect_uri": ["https://gw.example.com/login"],
    }


# -- roles and settings -----------------------------------------------------------------------


def test_role_for():
    admins, viewers = ["/a", "/b"], ["/v"]
    assert role_for(frozenset({"/b"}), admins, viewers) == "admin"
    assert role_for(frozenset({"/v", "/a"}), admins, viewers) == "admin"
    assert role_for(frozenset({"/v"}), admins, viewers) == "viewer"
    assert role_for(frozenset({"/x"}), admins, viewers) is None
    assert role_for(frozenset(), admins, []) is None


def test_roles_digest_changes_with_the_groups_only():
    assert roles_digest(["/a", "/b"], ["/v"]) == roles_digest(["/b", "/a"], ["/v"])
    assert roles_digest(["/a"], ["/v"]) != roles_digest(["/a", "/v"], [])
    assert roles_digest(["/a"], []) != roles_digest(["/b"], [])


def test_company_login_needs_admin_groups(tmp_path):
    with pytest.raises(ValidationError, match="MCPGW_ADMIN_GROUPS must be set"):
        settings(tmp_path, admin_groups=[])


def test_company_login_settings_belong_together(tmp_path):
    with pytest.raises(ValidationError, match="needs MCPGW_OIDC_ISSUER"):
        settings(tmp_path, oidc_issuer=None, oidc_preset=None)
    with pytest.raises(ValidationError, match="MCPGW_ADMIN_GROUPS is set but"):
        settings(tmp_path, ui_oidc_client_id=None, ui_oidc_client_secret=None)
    with pytest.raises(ValidationError, match="must include openid"):
        settings(tmp_path, ui_oidc_scopes="profile email")


def test_client_secret_from_a_file(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text(SECRET + "\n")
    s = settings(tmp_path, ui_oidc_client_secret=None, ui_oidc_client_secret_file=secret)
    assert s.ui_oidc_client_secret.get_secret_value() == SECRET
    with pytest.raises(ValidationError, match="not both"):
        settings(tmp_path, ui_oidc_client_secret_file=secret)
    with pytest.raises(ValidationError) as error:
        settings(tmp_path, ui_oidc_client_secret=None, ui_oidc_client_secret_file=tmp_path / "no")
    assert SECRET not in str(error.value)


def test_groups_are_comma_separated_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("MCPGW_ADMIN_GROUPS", "/console-admins, /platform ")
    monkeypatch.setenv("MCPGW_VIEWER_GROUPS", "")
    keys = tmp_path / "keys"
    keys.write_text(Vault.new_key() + "\n")
    s = Settings(
        database_url="postgresql://x@127.0.0.1/x",
        encryption_keys_file=keys,
        oidc_issuer=ISS,
        oidc_preset="keycloak",
        ui_oidc_client_id=CLIENT,
    )
    assert s.admin_groups == ["/console-admins", "/platform"] and s.viewer_groups == []
    assert s.console_login
