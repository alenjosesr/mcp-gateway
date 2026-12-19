"""Company login for the console: the OIDC authorization-code flow with PKCE, and roles.

Why this exists: ADR section 10. People sign in to the console with the
company login instead of sharing the local admin's password, and what they
may do follows their groups: ``MCPGW_ADMIN_GROUPS`` may change everything,
``MCPGW_VIEWER_GROUPS`` may only look, and anyone else gets no session.

The flow (OpenID Connect Core 1.0, section 3.1, with PKCE from RFC 7636):

1. ``start``: a new ``state``, ``nonce`` and PKCE verifier are sealed into a
   short-lived cookie (``FLOW_COOKIE``: encrypted and signed with a key
   derived from the encryption key, valid for ``FLOW_S``, HttpOnly,
   SameSite=Lax so it comes back on the login's redirect). The browser goes to
   the login's authorization endpoint with the S256 challenge.
2. ``finish``: the ``state`` in the redirect must be the cookie's. The code is
   exchanged at the token endpoint with the verifier (and the client secret,
   when the client is confidential). The ID token must be signed by the login
   (``OidcVerifier.claims``, shared with company tokens on ``/mcp``), name the
   configured issuer, have the console's client ID as audience, not be
   expired, and carry the cookie's ``nonce``. A replayed code is refused by
   the login itself.
3. Groups come from the ID token, or from the userinfo endpoint when the ID
   token doesn't carry the groups claim (some logins only put it there). The
   role is decided here, once per login; it is not refreshed during the
   8-hour session.

What this never does: accept an ID token or access token as a credential on
the admin API. The only thing a login produces is a row in ``ui_session`` and
its cookie (``mcpgw.identity``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx2
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from mcpgw.crypto import Vault
from mcpgw.oidc import MAX_ID, PRESETS, Discovery, OidcVerifier, json_object, read_groups
from mcpgw.settings import Settings

log = logging.getLogger("mcpgw.console_login")

#: The cookie that carries one sign-in's state, nonce and PKCE verifier.
FLOW_COOKIE = "mcpgw_login"
#: Only the two endpoints of the flow ever see it.
FLOW_PATH = "/api/auth/oidc"
#: How long a sign-in at the company login may take, in seconds.
FLOW_S = 600
CALLBACK = f"{FLOW_PATH}/callback"


class LoginRefused(Exception):
    """The company login didn't end in a session.

    ``code`` is what the login page shows a message for (``ui/src/pages/Auth.tsx``);
    the message itself goes only to our log, because it may name the reason an
    attacker would like to know.
    """

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class Flow:
    """What one sign-in must find again when the login sends the browser back."""

    state: str
    nonce: str
    verifier: str


@dataclass(frozen=True)
class Person:
    """Who signed in, and with which role."""

    username: str
    display_name: str
    role: str


def role_for(
    groups: frozenset[str], admin_groups: list[str], viewer_groups: list[str]
) -> str | None:
    """``admin``, ``viewer`` or ``None`` (no access). Admin wins if both match."""
    if groups & set(admin_groups):
        return "admin"
    if groups & set(viewer_groups):
        return "viewer"
    return None


def roles_digest(admin_groups: list[str], viewer_groups: list[str]) -> str:
    """A digest of the role settings; a session made under other settings has ended."""
    text = json.dumps([sorted(admin_groups), sorted(viewer_groups)])
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def pkce_challenge(verifier: str) -> str:
    """The S256 code challenge of a verifier (RFC 7636, section 4.2)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _text(value: Any) -> str | None:
    return value.strip()[:MAX_ID] if isinstance(value, str) and value.strip() else None


def _subject(sub: str) -> str:
    """``sub`` as a username: as it is when it fits the column, else ``sub:`` and a hash.

    A hash and not a cut, so two long subjects that start alike stay two people
    in the change log. One issuer is accepted, so ``sub`` alone names a person.
    """
    sub = sub.strip()
    if len(sub) <= MAX_ID:
        return sub
    return "sub:" + hashlib.sha256(sub.encode()).hexdigest()[:40]


def person_name(claims: dict[str, Any]) -> str:
    """The name a session and the change log keep: a readable label and ``sub``.

    ``preferred_username`` and an unverified ``email`` can be changed by the
    person at some providers, so on their own they would let one person act
    under another's name. ``sub`` is fixed per person, so it is always part of
    the name: ``carol (f1c3…)``. A bare subject that reads as the local admin
    gets ``(company login)``, so no company name is ever ``admin``.
    """
    subject = _subject(claims["sub"])
    email = _text(claims.get("email")) if claims.get("email_verified") is True else None
    label = _text(claims.get("preferred_username")) or email
    if not label or label == subject:
        # The local admin is always "admin"; a company login must never read as it.
        return f"{subject} (company login)" if subject.casefold() == "admin" else subject
    return f"{label[: MAX_ID - len(subject) - 3]} ({subject})"


class ConsoleLogin:
    """Company login for the console, built from the settings once per process."""

    def __init__(
        self,
        settings: Settings,
        vault: Vault,
        *,
        discovery: Discovery | None = None,
        now: Callable[[], float] = time.time,
    ):
        assert settings.ui_oidc_client_id and settings.oidc_issuer  # checked by Settings
        self.name = settings.ui_oidc_name
        self.client_id = settings.ui_oidc_client_id
        self.secret = (
            settings.ui_oidc_client_secret.get_secret_value()
            if settings.ui_oidc_client_secret
            else None
        )
        self.scopes = settings.ui_oidc_scopes
        self.ui_url = settings.ui_url or settings.public_url
        self.redirect_uri = f"{self.ui_url}{CALLBACK}"
        self.groups_claim = settings.oidc_groups_claim
        self.admin_groups = settings.admin_groups
        self.viewer_groups = settings.viewer_groups
        self.digest = roles_digest(settings.admin_groups, settings.viewer_groups)
        self.discovery = discovery or Discovery(settings.oidc_issuer)
        # Only ``claims()`` is used, so the preset (person test, client ID) plays no part.
        self.verifier = OidcVerifier(
            self.discovery, audience=self.client_id, preset=PRESETS["generic"], now=now
        )
        self._sealer = MultiFernet(
            [Fernet(base64.urlsafe_b64encode(k)) for k in vault.derive("console-login")]
        )

    # -- the flow cookie ---------------------------------------------------------------

    def seal(self, flow: Flow) -> str:
        """The cookie value for a flow: encrypted, signed and timestamped."""
        data = json.dumps({"s": flow.state, "n": flow.nonce, "v": flow.verifier})
        return self._sealer.encrypt(data.encode()).decode("ascii")

    def unseal(self, value: str | None) -> Flow | None:
        """The flow in a cookie, or ``None`` if it is missing, changed or older than ``FLOW_S``."""
        if not value:
            return None
        try:
            data = json.loads(self._sealer.decrypt(value.encode("ascii"), ttl=FLOW_S))
            return Flow(state=data["s"], nonce=data["n"], verifier=data["v"])
        except (InvalidToken, ValueError, KeyError, TypeError, UnicodeError):
            return None

    # -- step 1 --------------------------------------------------------------------------

    async def start(self) -> tuple[str, str]:
        """The authorization URL to send the browser to, and the flow cookie's value."""
        metadata = await self.discovery.document()
        if not metadata:
            raise LoginRefused("unavailable", "the company login isn't answering")
        try:
            endpoint = self.discovery.endpoint(metadata.get("authorization_endpoint"))
        except ValueError as error:
            raise LoginRefused("unavailable", str(error)) from None
        flow = Flow(
            state=secrets.token_urlsafe(32),
            nonce=secrets.token_urlsafe(32),
            verifier=secrets.token_urlsafe(48),  # 64 characters, within RFC 7636's 43 to 128
        )
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "scope": self.scopes,
                "state": flow.state,
                "nonce": flow.nonce,
                "code_challenge": pkce_challenge(flow.verifier),
                "code_challenge_method": "S256",
            }
        )
        separator = "&" if urlsplit(endpoint).query else "?"
        return f"{endpoint}{separator}{query}", self.seal(flow)

    # -- step 2 --------------------------------------------------------------------------

    async def finish(self, params: Mapping[str, str], cookie: str | None) -> Person:
        """Check the login's redirect and return who signed in, or raise ``LoginRefused``."""
        if params.get("error"):
            # The person cancelled, or the login refused them. The login's own text is
            # not shown: it is free text from another system.
            raise LoginRefused("refused", f"the company login answered {params['error']!r}")
        flow = self.unseal(cookie)
        if flow is None:
            raise LoginRefused("expired", "no valid sign-in cookie (expired, or another browser)")
        if not hmac.compare_digest(params.get("state", "").encode(), flow.state.encode()):
            raise LoginRefused("state", "the state in the redirect isn't this browser's")
        # RFC 9207: a login that names itself in the redirect must be ours (mix-up defence).
        if "iss" in params and params["iss"] != self.discovery.issuer:
            raise LoginRefused("state", "the redirect names another issuer")
        code = params.get("code")
        if not code:
            raise LoginRefused("state", "the redirect has no code")
        metadata = await self.discovery.document()
        tokens = await self._exchange(metadata, code, flow.verifier)
        claims = await self.check_id_token(tokens.get("id_token"), flow.nonce)
        groups = await self._groups(metadata, claims, tokens.get("access_token"))
        username = person_name(claims)
        display = _text(claims.get("name")) or username
        role = role_for(groups, self.admin_groups, self.viewer_groups)
        if role is None:
            log.info("Console sign-in refused: %s is in no admin or viewer group", username)
            raise LoginRefused("no-access", f"{username} is in no admin or viewer group")
        log.info("Console sign-in: %s as %s", username, role)
        return Person(username=username, display_name=display, role=role)

    async def check_id_token(self, token: Any, nonce: str) -> dict[str, Any]:
        """The ID token's claims, if it is for us and this sign-in; raises ``LoginRefused``.

        Signature, issuer, audience (our client ID) and expiry are checked by
        ``OidcVerifier.claims``, exactly as for company tokens on ``/mcp``.
        """
        if not isinstance(token, str):
            raise LoginRefused("token", "the token endpoint sent no ID token")
        claims = await self.verifier.claims(token)
        if claims is None:
            raise LoginRefused("token", "the ID token isn't valid for this console")
        if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(
            claims["nonce"].encode(), nonce.encode()
        ):
            raise LoginRefused("token", "the ID token's nonce isn't this sign-in's")
        # OIDC Core 3.1.3.7: when ``azp`` is there, it must be our client ID.
        if "azp" in claims and claims["azp"] != self.client_id:
            raise LoginRefused("token", "the ID token was issued to another client")
        if not _text(claims.get("sub")):
            raise LoginRefused("token", "the ID token has no subject")
        return claims

    async def _exchange(self, metadata: dict[str, Any], code: str, verifier: str) -> dict:
        """Trade the code for tokens at the token endpoint."""
        try:
            url = self.discovery.endpoint(metadata.get("token_endpoint"))
        except ValueError as error:
            raise LoginRefused("unavailable", str(error)) from None
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": verifier,
            "client_id": self.client_id,
        }
        auth = None
        if self.secret is not None:
            # client_secret_basic is the default (OIDC Core 9); post only if the login
            # says it doesn't take basic.
            methods = metadata.get("token_endpoint_auth_methods_supported") or []
            if methods and "client_secret_basic" not in methods:
                form["client_secret"] = self.secret
            else:
                auth = httpx2.BasicAuth(self.client_id, self.secret)
        try:
            async with self.discovery.client() as client:
                response = await client.post(
                    url, data=form, auth=auth, headers={"Accept": "application/json"}
                )
                data = json_object(response, url)
        except (httpx2.HTTPError, ValueError) as error:
            raise LoginRefused("unavailable", f"the token endpoint failed: {error}") from None
        if response.status_code != 200:
            # Only the error code: the description is free text and may echo the request.
            raise LoginRefused(
                "exchange", f"the token endpoint refused the code: {data.get('error')!r}"
            )
        return data

    async def _groups(
        self, metadata: dict[str, Any], claims: dict[str, Any], access_token: Any
    ) -> frozenset[str]:
        """Groups from the ID token, or from userinfo when the ID token has no groups claim."""
        if self.groups_claim in claims:
            return read_groups(claims[self.groups_claim])
        if not isinstance(access_token, str) or not metadata.get("userinfo_endpoint"):
            return frozenset()
        try:
            url = self.discovery.endpoint(metadata["userinfo_endpoint"])
            async with self.discovery.client() as client:
                response = await client.get(
                    url,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Accept": "application/json",
                    },
                )
                response.raise_for_status()
                info = json_object(response, url)
        except (httpx2.HTTPError, ValueError) as error:
            log.warning("Can't read groups from the company login's userinfo: %s", error)
            return frozenset()
        # OIDC Core 5.3.2: the userinfo answer is only about this person if ``sub`` matches.
        if info.get("sub") != claims["sub"]:
            log.warning("The company login's userinfo named another subject; no groups")
            return frozenset()
        return read_groups(info.get(self.groups_claim))

    # -- logout --------------------------------------------------------------------------

    def logout_url(self) -> str | None:
        """Where to end the session at the login too (RP-initiated logout), if it supports it.

        Without ``id_token_hint`` (we don't keep ID tokens), the login may ask
        the person to confirm; that is its decision, and the console session is
        already over either way.
        """
        endpoint = self.discovery.metadata.get("end_session_endpoint")
        try:
            endpoint = self.discovery.endpoint(endpoint)
        except ValueError:
            return None
        query = urlencode(
            {"client_id": self.client_id, "post_logout_redirect_uri": f"{self.ui_url}/login"}
        )
        separator = "&" if urlsplit(endpoint).query else "?"
        return f"{endpoint}{separator}{query}"


def console_login_from_settings(settings: Settings, vault: Vault) -> ConsoleLogin | None:
    """The company login for the console, or ``None`` when it isn't set up."""
    return ConsoleLogin(settings, vault) if settings.console_login else None
