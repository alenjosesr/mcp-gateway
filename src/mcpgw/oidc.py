"""Company login (OIDC): discovery, signing keys, and who a checked token belongs to.

Why this exists: ADR section 10. Apps may call ``/mcp`` with a token from the
company login instead of an app key. A token counts only if the login signed
it, it has an expiry time, and it was issued for this gateway (the audience).
Then *our* claim rules say who is calling:

* **the app** is the pair (issuer, client ID). The client ID comes only from
  the claims the preset names (``azp``, ``client_id``, ``appid``, ``cid``).
  There is no fallback to ``sub``: FastMCP's ``client_id`` falls back to
  ``sub``, and in our test a person whose ``sub`` was ``support-assistant-prod``
  was read as the app of that name.
* **the person** is the pair (issuer, ``sub``), and only when the preset's
  person test says a person is behind the token. A client-credentials token
  never has a person, so rules that name groups never match it.
* **groups** are read as the login sends them (IDs, or paths in Keycloak),
  only for a person.

Why our own verifier and not FastMCP's ``JWTVerifier``: that one accepts a
token without ``exp``, has no leeway on ``exp``, checks one algorithm only and
has no discovery. Ours uses joserfc, which FastMCP already depends on.

Keys: discovery and the key set are read on first use and again after
``REFRESH_S``. A token signed with a key we don't know (the login rotated its
keys) makes us read them again, but at most once per ``RETRY_S``, so tokens
with made-up key IDs can't turn the gateway into a load generator for the
login. If the login is away, the keys we have keep working, and while one
request waits on a slow login the others use the keys we have instead of
waiting with it.

Company login for the console (``mcpgw.console_login``) reuses ``Discovery`` and
``OidcVerifier.claims`` with its own audience, the console's client ID.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx2
from joserfc import jws, jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet
from joserfc.jws import JWSRegistry
from joserfc.jwt import JWTClaimsRegistry

log = logging.getLogger("mcpgw.oidc")

#: Clock difference we accept on ``exp``, ``nbf`` and ``iat``, in seconds.
LEEWAY_S = 30
#: Discovery and keys are read again after this long, in seconds.
REFRESH_S = 3600
#: At most one fetch per this long when a key is unknown or a fetch failed.
RETRY_S = 30
#: Signed with a public key only. No ``HS*`` (a shared secret) and no ``none``.
ALGORITHMS = [
    "RS256",
    "RS384",
    "RS512",
    "PS256",
    "PS384",
    "PS512",
    "ES256",
    "ES384",
    "ES512",
    "EdDSA",
    "Ed25519",
]
#: The longest client ID, ``sub`` and group we accept (the database column size).
MAX_ID = 200
MAX_GROUPS = 1000
_LOCAL = {"localhost", "127.0.0.1", "::1"}


def _text(value: Any) -> str | None:
    """A non-empty string of at most ``MAX_ID`` characters, else ``None``."""
    return value if isinstance(value, str) and 0 < len(value) <= MAX_ID else None


# -- presets: how each company login marks a person --------------------------------------
#
# Each test gets the checked claims and the client ID we read, and answers
# ``True`` only on a *positive* sign of a person that the vendor documents.
# Without one the answer is "no person": that only ever removes access (rules
# with groups don't match), it never adds any. ``sub != client_id`` is not
# such a sign: a Keycloak service account's ``sub`` is its user's UUID, and an
# Entra app-only token's ``sub`` is the service principal's object ID.


def _keycloak_person(claims: dict[str, Any], client_id: str) -> bool:
    """Keycloak: a login session (``sid``), and none of the service-account signs.

    A person's token names the login session it came from in ``sid``; a
    client-credentials token has no login session (seen with Keycloak 26.8 in
    ``tests/integration/test_company_tokens.py``). Service accounts are users
    called ``service-account-<client>``, and since Keycloak 26.1 the realm's
    ``service_account`` client scope adds ``client_id`` to their tokens "for
    client_credentials grant" (older releases: ``clientId``). Each of those
    means "no person", whatever else the token says.
    https://www.keycloak.org/docs/latest/server_admin/#_service_accounts
    https://www.keycloak.org/docs/latest/upgrading/ (26.1.0: "New client scope
    service_account"; "Token Claim Name ... changed from clientId to client_id")
    """
    username = claims.get("preferred_username")
    return (
        _text(claims.get("sid")) is not None
        and "client_id" not in claims
        and "clientId" not in claims
        and not (isinstance(username, str) and username.startswith("service-account-"))
    )


def _entra_person(claims: dict[str, Any], client_id: str) -> bool:
    """Entra ID: ``idtyp`` is ``user`` when that optional claim is on.

    Without it, ``scp`` decides: it is "only included for user tokens"; app
    tokens carry ``roles`` instead.
    https://learn.microsoft.com/en-us/entra/identity-platform/access-token-claims-reference
    https://learn.microsoft.com/en-us/entra/identity-platform/optional-claims-reference (idtyp)
    """
    if "idtyp" in claims:
        return claims["idtyp"] == "user"
    return "scp" in claims


def _okta_person(claims: dict[str, Any], client_id: str) -> bool:
    """Okta custom authorization servers: ``uid`` is "a unique identifier for the
    user. It isn't included in the access token if there is no user bound to it."
    https://developer.okta.com/docs/api/openapi/okta-oauth/guides/overview/
    """
    return _text(claims.get("uid")) is not None


def _auth0_person(claims: dict[str, Any], client_id: str) -> bool:
    """Auth0: a user's ``sub`` is their user ID, ``{identity provider id}|{unique
    id in the provider}``, such as ``auth0|507f1f77``. Machine-to-machine tokens
    have ``gty`` ``client-credentials`` and a ``sub`` of ``<client>@clients`` (or
    an agent's ID), never with a ``|``.
    https://auth0.com/docs/manage-users/user-accounts/identify-users
    https://auth0.com/docs/secure/tokens/access-tokens/access-token-profiles
    """
    sub = claims.get("sub")
    return claims.get("gty") != "client-credentials" and isinstance(sub, str) and "|" in sub


def _never_person(claims: dict[str, Any], client_id: str) -> bool:
    """``generic`` without ``MCPGW_OIDC_PERSON_CLAIM``: no token is a person."""
    return False


def _claim_has(value: Any, wanted: str | None) -> bool:
    """A claim is there and, if ``wanted`` is given, equals it (or a list holds it)."""
    if value is None or value in ("", [], {}):
        return False
    if wanted is None:
        return True
    if isinstance(value, bool):
        return str(value).lower() == wanted.lower()
    if isinstance(value, list):
        return wanted in value
    return str(value) == wanted


def person_claim_test(spec: str) -> Callable[[dict[str, Any], str], bool]:
    """The person test for ``MCPGW_OIDC_PERSON_CLAIM``: ``claim`` or ``claim=value``."""
    name, _, wanted = spec.partition("=")
    name, wanted = name.strip(), wanted.strip() or None
    if not name:
        raise ValueError("expected a claim name, such as uid or idtyp=user")
    return lambda claims, client_id: _claim_has(claims.get(name), wanted)


@dataclass(frozen=True)
class Preset:
    """Where one kind of company login puts the client ID, and its person test."""

    name: str
    client_id_claims: tuple[str, ...]
    is_person: Callable[[dict[str, Any], str], bool]


PRESETS: dict[str, Preset] = {
    # Keycloak: ``azp`` is the client that asked for the token, for people and
    # for service accounts alike.
    "keycloak": Preset("keycloak", ("azp",), _keycloak_person),
    # Entra ID: ``azp`` in v2.0 tokens, ``appid`` in v1.0 tokens (same reference).
    "entra": Preset("entra", ("azp", "appid"), _entra_person),
    # Okta: ``cid``, "Client ID of the client that requested the access token".
    "okta": Preset("okta", ("cid",), _okta_person),
    # Auth0: ``azp`` in the Auth0 token profile, ``client_id`` in the RFC 9068 one.
    "auth0": Preset("auth0", ("azp", "client_id"), _auth0_person),
    # Any login that follows RFC 9068, where ``client_id`` is required. RFC 9068
    # gives no reliable sign of a person, so there is none unless
    # ``MCPGW_OIDC_PERSON_CLAIM`` names one (``generic_preset``).
    "generic": Preset("generic", ("client_id",), _never_person),
}


def generic_preset(person_claim: str | None) -> Preset:
    """``generic`` with the configured sign of a person, or with none."""
    if not person_claim:
        return PRESETS["generic"]
    return Preset("generic", ("client_id",), person_claim_test(person_claim))


@dataclass(frozen=True)
class Caller:
    """Who a checked token belongs to."""

    issuer: str
    client_id: str
    #: ``sub``, only when the preset's person test matched.
    person: str | None
    #: As the login sends them; always empty without a person.
    groups: frozenset[str]
    expires_at: int


def read_groups(value: Any) -> frozenset[str]:
    """Group IDs from the groups claim: a list of strings, or one string."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return frozenset()
    return frozenset(g for g in value[:MAX_GROUPS] if _text(g))


def read_caller(
    claims: dict[str, Any],
    preset: Preset,
    *,
    client_id_claims: tuple[str, ...] | None = None,
    groups_claim: str = "groups",
) -> Caller | None:
    """Apply our claim rules to checked claims. ``None`` if there is no client ID."""
    client_id = next(
        (
            c
            for name in client_id_claims or preset.client_id_claims
            if (c := _text(claims.get(name)))
        ),
        None,
    )
    if client_id is None:
        return None  # never ``sub`` in its place
    sub = _text(claims.get("sub"))
    person = sub if sub and preset.is_person(claims, client_id) else None
    return Caller(
        issuer=claims["iss"],
        client_id=client_id,
        person=person,
        groups=read_groups(claims.get(groups_claim)) if person else frozenset(),
        expires_at=int(claims["exp"]),
    )


def check_issuer(issuer: str) -> str:
    """An https issuer, or http on this computer. Raises ``ValueError`` otherwise."""
    parts = urlsplit(issuer)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"expected an https:// address, found {issuer!r}")
    if parts.scheme == "http" and parts.hostname not in _LOCAL:
        raise ValueError("the company login must use https:// (plain http only on localhost)")
    if parts.query or parts.fragment:
        raise ValueError("expected an issuer address without ? or #")
    return issuer


def json_object(response: httpx2.Response, url: str) -> dict[str, Any]:
    """A JSON object of at most 1 MB from the company login."""
    if len(response.content) > 1024 * 1024:
        raise ValueError(f"{url} answered with more than 1 MB")
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError(f"{url} didn't answer with a JSON object")
    return data


class Discovery:
    """The login's published settings and signing keys, kept fresh."""

    def __init__(
        self,
        issuer: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        client: Callable[[], httpx2.AsyncClient] | None = None,
    ):
        self.issuer = check_issuer(issuer)
        self.metadata: dict[str, Any] = {}
        self.keys: KeySet | None = None
        self._clock = clock
        self._client = client or (
            lambda: httpx2.AsyncClient(
                timeout=httpx2.Timeout(10.0), follow_redirects=False, trust_env=False
            )
        )
        self._fetched_at: float | None = None
        self._tried_at: float | None = None
        self._lock = asyncio.Lock()
        self.fetches = 0

    def _knows(self, kid: str | None) -> bool:
        if self.keys is None:
            return False
        if kid is None:
            return len(self.keys.keys) == 1
        return any(k.kid == kid for k in self.keys.keys)

    def _fresh(self) -> bool:
        return self._fetched_at is not None and self._clock() - self._fetched_at < REFRESH_S

    async def _refresh(self, have: Callable[[], bool]) -> None:
        """Fetch again unless what ``have`` checks is there and fresh; rate limited."""
        if self._fresh() and have():
            return
        if have() and self._lock.locked():
            # Another request is already fetching. The keys we hold still work,
            # so don't queue behind a login that may take 10-20 s to answer.
            return
        async with self._lock:
            if self._fresh() and have():
                return  # another request fetched them while we waited
            now = self._clock()
            if self._tried_at is not None and now - self._tried_at < RETRY_S:
                return  # rate limited: what we have, or nothing
            self._tried_at = now
            try:
                await self._fetch()
                self._fetched_at = now
            except (httpx2.HTTPError, ValueError, KeyError, TypeError, JoseError) as error:
                # The keys we have keep working while the login is away.
                log.warning("Can't read the company login's keys: %s", error)

    async def key_set(self, kid: str | None) -> KeySet | None:
        """The keys to check a token signed with ``kid``; fetched again if needed."""
        await self._refresh(lambda: self._knows(kid))
        return self.keys

    async def document(self) -> dict[str, Any]:
        """The discovery document; empty while the login has never answered."""
        await self._refresh(lambda: bool(self.metadata))
        return self.metadata

    def endpoint(self, url: Any) -> str:
        """An address from the discovery document: https, or http for a local http issuer."""
        local_http = urlsplit(self.issuer).scheme == "http"
        if not isinstance(url, str) or not (
            url.startswith("https://") or (local_http and url.startswith("http://"))
        ):
            raise ValueError(f"the company login's addresses must use https://, found {url!r}")
        return url

    def client(self) -> httpx2.AsyncClient:
        """An HTTP client for the login: no redirects, no proxy settings from the environment."""
        return self._client()

    async def _get_json(self, client: httpx2.AsyncClient, url: str) -> dict[str, Any]:
        response = await client.get(url, headers={"Accept": "application/json"})
        response.raise_for_status()
        return json_object(response, url)

    async def _fetch(self) -> None:
        self.fetches += 1
        async with self._client() as client:
            url = self.issuer.rstrip("/") + "/.well-known/openid-configuration"
            metadata = await self._get_json(client, url)
            # OpenID Connect Discovery 1.0, section 4.3: the issuer in the
            # document must be exactly the one we asked.
            if metadata.get("issuer") != self.issuer:
                raise ValueError(
                    f"the discovery document names the issuer {metadata.get('issuer')!r}, "
                    f"not {self.issuer!r}"
                )
            jwks = await self._get_json(client, self.endpoint(metadata["jwks_uri"]))
        # joserfc refuses a key published with "use": "enc" for a signature.
        self.keys = KeySet.import_key_set({"keys": jwks.get("keys", [])})
        self.metadata = metadata


class OidcVerifier:
    """Checks a company token and reads who it belongs to (``Caller``), or ``None``."""

    def __init__(
        self,
        discovery: Discovery,
        *,
        audience: str,
        preset: Preset,
        client_id_claims: tuple[str, ...] | None = None,
        groups_claim: str = "groups",
        now: Callable[[], float] = time.time,
    ):
        self.discovery = discovery
        self.audience = audience
        self.preset = preset
        self.client_id_claims = client_id_claims
        self.groups_claim = groups_claim
        self._now = now

    async def verify(self, token: str) -> Caller | None:
        """``None`` for any token that isn't valid here; the reason goes to the debug log."""
        claims = await self.claims(token)
        if claims is None:
            return None
        return read_caller(
            claims,
            self.preset,
            client_id_claims=self.client_id_claims,
            groups_claim=self.groups_claim,
        )

    async def claims(self, token: str) -> dict[str, Any] | None:
        """The claims of a token signed by the login, for our audience and not expired."""
        try:
            header = jws.extract_compact(token.encode()).headers()
        except (JoseError, ValueError, TypeError, UnicodeError):
            return None
        if header.get("alg") not in ALGORITHMS:
            return None  # before the key lookup: junk can't make us fetch keys
        kid = header.get("kid")
        keys = await self.discovery.key_set(kid if isinstance(kid, str) else None)
        if keys is None:
            return None
        try:
            claims = jwt.decode(
                token,
                keys,
                algorithms=ALGORITHMS,
                registry=JWSRegistry(algorithms=ALGORITHMS, strict_check_header=False),
            ).claims
            JWTClaimsRegistry(
                now=int(self._now()),
                leeway=LEEWAY_S,
                iss={"essential": True, "value": self.discovery.issuer},
                aud={"essential": True, "value": self.audience},
                exp={"essential": True},
            ).validate(claims)
        except (JoseError, ValueError, TypeError, KeyError) as error:
            log.debug("Refused a company token: %s", type(error).__name__)
            return None
        return claims


def verifier_from_settings(settings) -> OidcVerifier | None:
    """The verifier for ``/mcp``, or ``None`` when ``MCPGW_OIDC_ISSUER`` isn't set."""
    if not settings.oidc_issuer:
        return None
    if settings.oidc_preset == "generic":
        preset = generic_preset(settings.oidc_person_claim)
        if not settings.oidc_person_claim:
            log.warning(
                "MCPGW_OIDC_PRESET is generic and MCPGW_OIDC_PERSON_CLAIM is not set: no "
                "company token counts as a person, so rules with groups match nobody"
            )
    else:
        preset = PRESETS[settings.oidc_preset]
    return OidcVerifier(
        Discovery(settings.oidc_issuer),
        audience=settings.oidc_audience,
        preset=preset,
        client_id_claims=tuple(settings.oidc_client_id_claims) or None,
        groups_claim=settings.oidc_groups_claim,
    )
