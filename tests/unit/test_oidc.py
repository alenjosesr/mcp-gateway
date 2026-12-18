"""Company tokens: the claim rules of each preset, and the token checks.

The payloads follow each vendor's documented access token format, quoted from
the pages cited in ``mcpgw.oidc``. The Entra ID ones are the sample tokens on
https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens,
decoded. The token checks use our own keys and a fake login over
``httpx2.MockTransport``: no network.
"""

from __future__ import annotations

import base64
import hmac
import json
import time

import httpx2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from joserfc import jwt
from joserfc.jwk import ECKey, RSAKey

from mcpgw.oidc import (
    LEEWAY_S,
    PRESETS,
    RETRY_S,
    Discovery,
    OidcVerifier,
    check_issuer,
    read_caller,
)

# -- claim rules per preset -----------------------------------------------------------------

KEYCLOAK_ISS = "https://sso.example.com/realms/acme"

KEYCLOAK_PERSON = {
    "exp": 1766000000,
    "iat": 1765999700,
    "iss": KEYCLOAK_ISS,
    "aud": "https://gw.example.com/mcp",
    "sub": "7f1c9a52-6a0e-4b8e-9d55-2f4f0c1a9e11",
    "typ": "Bearer",
    "azp": "support-assistant",
    "preferred_username": "ada",
    "groups": ["/support-leads", "/staff"],
}
#: Client credentials: the realm's ``service_account`` scope adds ``client_id``,
#: and the service account's user is ``service-account-<client>``.
KEYCLOAK_SERVICE = {
    "exp": 1766000000,
    "iss": KEYCLOAK_ISS,
    "aud": "https://gw.example.com/mcp",
    "sub": "0b7f3f0e-5e57-4c55-8a3c-8d1e4f2b6a10",
    "azp": "support-assistant",
    "client_id": "support-assistant",
    "clientHost": "10.0.0.7",
    "clientAddress": "10.0.0.7",
    "preferred_username": "service-account-support-assistant",
    "groups": ["/support-leads"],  # a service account put into a group gets no group rules
}
ENTRA_V1_USER = {
    "aud": "ef1da9d4-ff77-4c3e-a005-840c3f830745",
    "iss": "https://sts.windows.net/fa15d692-e9c7-4460-a743-29f29522229/",
    "exp": 1537237006,
    "appid": "75dbe77f-10a3-4e59-85fd-8c127544f17c",
    "oid": "02223b6b-aa1d-42d4-9ec0-1b2bb9194438",
    "scp": "user_impersonation",
    "sub": "l3_roISQU222bULS9yi2k0XpqpOiMz5H3ZACo1GeXA",
    "tid": "fa15d692-e9c7-4460-a743-29f2956fd429",
    "ver": "1.0",
}
ENTRA_V2_USER = {
    "aud": "6e74172b-be56-4843-9ff4-e66a39bb12e3",
    "iss": "https://login.microsoftonline.com/72f988bf-86f1-41af-91ab-2d7cd011db47/v2.0",
    "exp": 1537234948,
    "azp": "6e74172b-be56-4843-9ff4-e66a39bb12e3",
    "oid": "690222be-ff1a-4d56-abd1-7e4f7d38e474",
    "preferred_username": "abeli@microsoft.com",
    "scp": "access_as_user",
    "sub": "HKZpfaHyWadeOouYlitjrI-KffTm222X5rrV3xDqfKQ",
    "tid": "72f988bf-86f1-41af-91ab-2d7cd011db47",
    "groups": ["0b2c6a8e-6a3f-4c1e-9f1a-1d2c3b4a5e6f"],
    "ver": "2.0",
}
#: An app-only v2.0 token: ``roles`` instead of ``scp``; ``sub`` is the service principal.
ENTRA_V2_APP = {
    "aud": "6e74172b-be56-4843-9ff4-e66a39bb12e3",
    "iss": "https://login.microsoftonline.com/72f988bf-86f1-41af-91ab-2d7cd011db47/v2.0",
    "exp": 1537234948,
    "azp": "a7c1b9d2-1e3f-4a5b-8c7d-9e0f1a2b3c4d",
    "oid": "5d9f0e1a-2b3c-4d5e-8f9a-0b1c2d3e4f5a",
    "roles": ["Tools.Call"],
    "sub": "5d9f0e1a-2b3c-4d5e-8f9a-0b1c2d3e4f5a",
    "tid": "72f988bf-86f1-41af-91ab-2d7cd011db47",
    "ver": "2.0",
}
OKTA_USER = {
    "ver": 1,
    "jti": "AT.0mP4JKAZX1iACIT4vbEDF7LpvDVjxypPMf0D7uX39RE",
    "iss": "https://acme.okta.com/oauth2/aus8abcdefg",
    "aud": "https://api.example.com",
    "sub": "00ujmkLgagxeRrAg20g3",
    "iat": 1467145094,
    "exp": 1467148694,
    "cid": "nmdP1fcyvdVO11AL7ECm",
    "uid": "00ujmkLgagxeRrAg20g3",
    "scp": ["openid", "email", "flights", "custom"],
    "groups": ["Support Leads"],
}
#: Client credentials: no user bound, so no ``uid``; ``sub`` is the client ID.
OKTA_SERVICE = {
    "ver": 1,
    "iss": "https://acme.okta.com/oauth2/aus8abcdefg",
    "aud": "https://api.example.com",
    "sub": "nmdP1fcyvdVO11AL7ECm",
    "exp": 1467148694,
    "cid": "nmdP1fcyvdVO11AL7ECm",
    "scp": ["tools"],
}
AUTH0_USER = {
    "iss": "https://acme.auth0.com/",
    "sub": "auth0|123456",
    "aud": ["https://gw.example.com/mcp", "https://acme.auth0.com/userinfo"],
    "azp": "my_client_id",
    "exp": 1311281970,
    "iat": 1311280970,
    "scope": "openid profile read:patients read:admin",
}
AUTH0_M2M = {
    "iss": "https://acme.auth0.com/",
    "sub": "awZfdIir8YFdGZWkvCejDoUb7SjTDicx@clients",
    "aud": "https://gw.example.com/mcp",
    "azp": "awZfdIir8YFdGZWkvCejDoUb7SjTDicx",
    "exp": 1311281970,
    "gty": "client-credentials",
}
#: The RFC 9068 token profile: ``client_id`` instead of ``azp``, and no ``gty``.
AUTH0_M2M_RFC9068 = {
    "iss": "https://acme.auth0.com/",
    "sub": "awZfdIir8YFdGZWkvCejDoUb7SjTDicx@clients",
    "aud": "https://gw.example.com/mcp",
    "client_id": "awZfdIir8YFdGZWkvCejDoUb7SjTDicx",
    "exp": 1311281970,
    "jti": "a1b2c3",
}


@pytest.mark.parametrize(
    ("preset", "claims", "client_id", "person", "groups"),
    [
        (
            "keycloak",
            KEYCLOAK_PERSON,
            "support-assistant",
            KEYCLOAK_PERSON["sub"],
            {"/support-leads", "/staff"},
        ),
        ("keycloak", KEYCLOAK_SERVICE, "support-assistant", None, set()),
        (
            "entra",
            ENTRA_V1_USER,
            "75dbe77f-10a3-4e59-85fd-8c127544f17c",
            ENTRA_V1_USER["sub"],
            set(),
        ),
        (
            "entra",
            ENTRA_V2_USER,
            "6e74172b-be56-4843-9ff4-e66a39bb12e3",
            ENTRA_V2_USER["sub"],
            {"0b2c6a8e-6a3f-4c1e-9f1a-1d2c3b4a5e6f"},
        ),
        ("entra", ENTRA_V2_APP, "a7c1b9d2-1e3f-4a5b-8c7d-9e0f1a2b3c4d", None, set()),
        ("okta", OKTA_USER, "nmdP1fcyvdVO11AL7ECm", "00ujmkLgagxeRrAg20g3", {"Support Leads"}),
        ("okta", OKTA_SERVICE, "nmdP1fcyvdVO11AL7ECm", None, set()),
        ("auth0", AUTH0_USER, "my_client_id", "auth0|123456", set()),
        ("auth0", AUTH0_M2M, "awZfdIir8YFdGZWkvCejDoUb7SjTDicx", None, set()),
        ("auth0", AUTH0_M2M_RFC9068, "awZfdIir8YFdGZWkvCejDoUb7SjTDicx", None, set()),
        (
            "generic",
            {**AUTH0_M2M_RFC9068, "sub": "awZfdIir8YFdGZWkvCejDoUb7SjTDicx"},
            "awZfdIir8YFdGZWkvCejDoUb7SjTDicx",
            None,
            set(),
        ),
        (
            "generic",
            {**AUTH0_M2M_RFC9068, "sub": "ada", "groups": "leads"},
            "awZfdIir8YFdGZWkvCejDoUb7SjTDicx",
            "ada",
            {"leads"},
        ),
    ],
)
def test_claim_rules_per_preset(preset, claims, client_id, person, groups):
    caller = read_caller(claims, PRESETS[preset])
    assert caller is not None
    assert (caller.issuer, caller.client_id) == (claims["iss"], client_id)
    assert caller.person == person
    assert caller.groups == frozenset(groups)


def test_entra_idtyp_wins_over_scp():
    # The optional ``idtyp`` claim is the documented way to tell; it decides when present.
    assert read_caller({**ENTRA_V2_USER, "idtyp": "app"}, PRESETS["entra"]).person is None
    assert read_caller({**ENTRA_V2_APP, "idtyp": "user"}, PRESETS["entra"]).person is not None


def test_keycloak_service_account_without_client_id_claim_is_still_no_person():
    # An admin removed the realm's service_account scope: the user name still tells.
    claims = {k: v for k, v in KEYCLOAK_SERVICE.items() if k != "client_id"}
    assert read_caller(claims, PRESETS["keycloak"]).person is None


def test_no_client_id_means_no_app_never_sub():
    # The ADR case: a person whose ``sub`` happens to be an app's client ID.
    claims = {"iss": KEYCLOAK_ISS, "exp": 1766000000, "sub": "support-assistant-prod"}
    for preset in PRESETS.values():
        assert read_caller(claims, preset) is None


def test_client_id_claims_can_be_overridden_and_long_values_refused():
    claims = {**KEYCLOAK_PERSON, "appid": "other-client"}
    assert read_caller(claims, PRESETS["keycloak"], client_id_claims=("appid",)).client_id == (
        "other-client"
    )
    assert read_caller({**KEYCLOAK_PERSON, "azp": "x" * 201}, PRESETS["keycloak"]) is None
    many = read_caller({**KEYCLOAK_PERSON, "groups": ["a" * 201, "ok", 7]}, PRESETS["keycloak"])
    assert many.groups == {"ok"}


def test_groups_claim_name_is_configurable():
    claims = {**OKTA_USER, "https://acme.example/groups": ["leads"]}
    caller = read_caller(claims, PRESETS["okta"], groups_claim="https://acme.example/groups")
    assert caller.groups == {"leads"}


def test_issuer_must_be_https_except_on_this_computer():
    assert check_issuer("https://sso.example.com/realms/acme")
    assert check_issuer("http://127.0.0.1:8081/realms/acme")
    for bad in ("http://sso.example.com/realms/acme", "ftp://x", "https://sso.example.com/?a=b"):
        with pytest.raises(ValueError):
            check_issuer(bad)


# -- token checks against a fake login ------------------------------------------------------

ISS = "https://sso.example.com/realms/acme"
AUD = "https://gw.example.com/mcp"


class FakeLogin:
    """Discovery and a key set over a mock transport, counting fetches."""

    def __init__(self):
        self.keys = [RSAKey.generate_key(2048, {"kid": "k1", "use": "sig"}, private=True)]
        self.extra: list[dict] = []
        self.issuer = ISS
        self.jwks_fetches = 0
        self.fail = False

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        if self.fail:
            return httpx2.Response(503)
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx2.Response(
                200,
                json={"issuer": self.issuer, "jwks_uri": f"{ISS}/protocol/openid-connect/certs"},
            )
        self.jwks_fetches += 1
        return httpx2.Response(
            200, json={"keys": [k.as_dict(private=False) for k in self.keys] + self.extra}
        )

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self.handler))

    def token(self, key=None, alg="RS256", header=None, **claims) -> str:
        key = key or self.keys[0]
        body = {
            "iss": ISS,
            "aud": AUD,
            "exp": int(time.time()) + 300,
            "iat": int(time.time()),
            "sub": "7f1c9a52",
            "azp": "support-assistant",
            "preferred_username": "ada",
            "groups": ["/support-leads"],
            **claims,
        }
        for k in [k for k, v in body.items() if v is None]:
            del body[k]
        head = {"alg": alg, "kid": key.kid, **(header or {})}
        return jwt.encode(head, body, key, algorithms=[alg])


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def login():
    return FakeLogin()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def verifier(login, clock):
    return OidcVerifier(
        Discovery(ISS, clock=clock, client=login.client),
        audience=AUD,
        preset=PRESETS["keycloak"],
    )


async def test_valid_token_gives_app_person_and_groups(verifier, login):
    caller = await verifier.verify(login.token())
    assert caller.client_id == "support-assistant"
    assert caller.person == "7f1c9a52"
    assert caller.groups == {"/support-leads"}


async def test_audience_may_be_one_of_a_list(verifier, login):
    assert await verifier.verify(login.token(aud=["other", AUD]))
    assert await verifier.verify(login.token(aud=["other"])) is None


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "https://other.example.com/mcp"},
        {"aud": None},
        {"iss": "https://sso.example.com/realms/other"},
        {"iss": None},
        {"exp": None},  # the ADR: a token must have an expiry time
        {"exp": int(time.time()) - LEEWAY_S - 5},
        {"nbf": int(time.time()) + LEEWAY_S + 60},
        {"iat": int(time.time()) + LEEWAY_S + 60},
        {"azp": None},  # no client ID: never read ``sub`` in its place
    ],
)
async def test_refused_tokens(verifier, login, claims):
    assert await verifier.verify(login.token(**claims)) is None


async def test_small_clock_difference_is_accepted(verifier, login):
    now = int(time.time())
    assert await verifier.verify(login.token(exp=now - LEEWAY_S + 5, nbf=now + LEEWAY_S - 5))


async def test_wrong_signature_and_foreign_key_are_refused(verifier, login):
    good = login.token()
    head, _body, sig = good.split(".")
    tampered = login.token(azp="admin-app").split(".")[1]
    assert await verifier.verify(f"{head}.{tampered}.{sig}") is None
    stranger = RSAKey.generate_key(2048, {"kid": "k1"}, private=True)  # same kid, other key
    assert await verifier.verify(login.token(key=stranger)) is None


def _raw(header: dict, claims: dict, sign) -> str:
    """A token built by hand, for forms joserfc refuses to make."""

    def part(data: dict) -> bytes:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=")

    signing_input = part(header) + b"." + part(claims)
    signature = base64.urlsafe_b64encode(sign(signing_input)).rstrip(b"=")
    return (signing_input + b"." + signature).decode()


def _claims() -> dict:
    return {"iss": ISS, "aud": AUD, "exp": int(time.time()) + 60, "azp": "support-assistant"}


async def test_symmetric_and_none_algorithms_are_refused(verifier, login):
    # HS256 "signed" with the public key's PEM: the classic algorithm confusion.
    pem = login.keys[0].as_pem(private=False)
    hs = _raw(
        {"alg": "HS256", "kid": "k1"},
        _claims(),
        lambda data: hmac.new(pem, data, "sha256").digest(),
    )
    assert await verifier.verify(hs) is None
    assert (
        await verifier.verify(_raw({"alg": "none", "kid": "k1"}, _claims(), lambda d: b"")) is None
    )


async def test_critical_header_and_garbage_are_refused(verifier, login):
    def rsa(data: bytes) -> bytes:
        return login.keys[0].private_key.sign(data, padding.PKCS1v15(), hashes.SHA256())

    assert await verifier.verify(_raw({"alg": "RS256", "kid": "k1"}, _claims(), rsa))  # the control
    crit = _raw({"alg": "RS256", "kid": "k1", "crit": ["x-new"], "x-new": 1}, _claims(), rsa)
    assert await verifier.verify(crit) is None
    for junk in ("", "a.b.c", "not a token", "eyJ.eyJ.", "mgw_abc"):
        assert await verifier.verify(junk) is None


async def test_rotated_key_is_fetched_again(verifier, login, clock):
    assert await verifier.verify(login.token())
    assert login.jwks_fetches == 1
    new = RSAKey.generate_key(2048, {"kid": "k2", "use": "sig"}, private=True)
    login.keys = [new]
    clock.t += RETRY_S + 1
    assert await verifier.verify(login.token(key=new))
    assert login.jwks_fetches == 2


async def test_unknown_key_ids_fetch_at_most_once_per_retry_interval(verifier, login, clock):
    assert await verifier.verify(login.token())
    stranger = RSAKey.generate_key(2048, {"kid": "made-up"}, private=True)
    clock.t += RETRY_S + 1
    for _ in range(20):
        assert await verifier.verify(login.token(key=stranger)) is None
    assert login.jwks_fetches == 2  # one fetch for the made-up kid, then rate limited
    assert await verifier.verify(login.token())  # the known key still works


async def test_keys_are_read_again_after_an_hour(verifier, login, clock):
    assert await verifier.verify(login.token())
    clock.t += 3601
    assert await verifier.verify(login.token())
    assert login.jwks_fetches == 2


async def test_login_away_keeps_the_keys_we_have(verifier, login, clock):
    assert await verifier.verify(login.token())
    login.fail = True
    clock.t += 3601
    assert await verifier.verify(login.token())


async def test_discovery_naming_another_issuer_is_refused(verifier, login):
    login.issuer = "https://evil.example.com"
    assert await verifier.verify(login.token()) is None
    assert login.jwks_fetches == 0


async def test_encryption_keys_are_ignored_and_ec_keys_work(verifier, login):
    enc = RSAKey.generate_key(2048, {"kid": "enc1"}, private=True)
    login.extra = [{**enc.as_dict(private=False), "use": "enc"}]  # published for encryption
    ec = ECKey.generate_key("P-256", {"kid": "ec1"}, private=True)
    login.keys.append(ec)
    assert await verifier.verify(login.token(key=ec, alg="ES256"))
    assert await verifier.verify(login.token(key=enc)) is None


async def test_service_account_token_has_no_person(verifier, login):
    caller = await verifier.verify(
        login.token(client_id="support-assistant", preferred_username="service-account-x")
    )
    assert caller.person is None
    assert caller.groups == frozenset()
