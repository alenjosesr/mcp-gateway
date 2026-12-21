"""Fetch one token from a token service, whatever its field names.

Why this exists: this is the part where real token services differ most
(ADR section 8). One function builds the request from the settings and reads
the answer, so a new service needs settings, not code.

``private_key_jwt`` (RFC 7523, release 2) sends no shared secret: each fetch
carries a fresh assertion the gateway signs with its private key, valid for
one minute and meant for this token URL only, so a copied assertion is of
little use. Signing uses joserfc (ADR section 22).

The ``resource`` field (RFC 8707) names the servers the token is for, by their
canonical addresses, as the MCP authorization specification asks of a client.
The gateway is the client here, so its own ``/mcp`` address is not one of them.
"""

from __future__ import annotations

import base64
import json
import secrets
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from joserfc import jwt
from joserfc.jwk import ECKey, RSAKey

from mcpgw.crypto import Secret
from mcpgw.egress import http_client, normalise_url
from mcpgw.redact import Redactor
from mcpgw.sign_in.types import ServiceTokenSettings
from mcpgw.tls import ssl_context

FETCH_TIMEOUT_S = 10.0
#: A token answer is a small JSON object. Reading more lets a broken or hostile
#: token service fill the gateway's memory.
MAX_ANSWER_BYTES = 64 * 1024
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
#: Short on purpose: an assertion is made for one fetch (RFC 7523 section 3).
ASSERTION_LIFETIME_S = 60


class FetchError(Exception):
    """The token service didn't give us a token. ``refused`` means the credentials were rejected."""

    def __init__(self, message: str, *, refused: bool = False):
        super().__init__(message)
        self.refused = refused


@dataclass(frozen=True)
class Fetched:
    """A token and when it stops working."""

    token: Secret
    issued_at: datetime
    expires_at: datetime


def _dig(data: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


def _jwt_exp(token: str) -> datetime | None:
    """Read ``exp`` from a JWT without checking it. We only need a hint for renewal."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        exp = json.loads(base64.urlsafe_b64decode(padded)).get("exp")
        return datetime.fromtimestamp(float(exp), UTC) if exp else None
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _expiry(settings: ServiceTokenSettings, body: Any, now: datetime) -> datetime | None:
    """When the token expires, from the field the settings name; ``None`` if there is none.

    Raises ``FetchError`` for a value we can't read, such as ``"3600s"``, so the
    failure is stored with a backoff like any other failed fetch. A date without
    an offset is taken as UTC: a naive datetime would break every later
    comparison with ``datetime.now(UTC)``.
    """
    fields = settings.response
    field, raw = None, None
    try:
        if fields.expires_in and isinstance(_dig(body, fields.expires_in), int | float | str):
            field, raw = fields.expires_in, _dig(body, fields.expires_in)
            return now + timedelta(seconds=float(raw))
        if fields.expires_in_ms and _dig(body, fields.expires_in_ms) is not None:
            field, raw = fields.expires_in_ms, _dig(body, fields.expires_in_ms)
            return now + timedelta(milliseconds=float(raw))
        if fields.expires_at and _dig(body, fields.expires_at):
            field, raw = fields.expires_at, _dig(body, fields.expires_at)
            if isinstance(raw, int | float):
                return datetime.fromtimestamp(float(raw), UTC)
            parsed = datetime.fromisoformat(str(raw))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (ValueError, TypeError, OverflowError, OSError):
        shown = str(raw)[:40]
        raise FetchError(f"can't read when the token expires: '{field}' is {shown!r}") from None
    return None


def read_answer(settings: ServiceTokenSettings, body: Any, now: datetime) -> Fetched:
    """Find the token and its expiry in the service's JSON answer."""
    token = _dig(body, settings.response.token) if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        message = _dig(body, "error_description") or _dig(body, "error") or _dig(body, "message")
        hint = f": {message}" if message else ""
        raise FetchError(f"the answer has no token at '{settings.response.token}'{hint}")
    expires_at = _expiry(settings, body, now) or _jwt_exp(token)
    expires_at = expires_at or now + timedelta(seconds=settings.default_lifetime_s)
    return Fetched(token=Secret(token), issued_at=now, expires_at=expires_at)


def credential(settings: ServiceTokenSettings, values: dict[str, Secret]) -> Secret:
    """The secret a fetch uses: the private key for a signed assertion, else the client secret."""
    signed = settings.send_credentials == "private_key_jwt"
    return values["private_key" if signed else "client_secret"]


def signing_key(alg: str, private_key_pem: str) -> RSAKey | ECKey:
    """The private key for ``alg``, or ``ValueError`` with a message an admin understands."""
    try:
        key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
    except (ValueError, TypeError):
        raise ValueError(
            "the private key is not an unencrypted PEM private key (-----BEGIN PRIVATE KEY-----)"
        ) from None
    if alg == "RS256":
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("RS256 needs an RSA private key. For an EC key, choose ES256.")
        if key.key_size < 2048:
            raise ValueError(f"the RSA key has {key.key_size} bits; at least 2048 are needed")
        return RSAKey.import_key(private_key_pem)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError("ES256 needs an EC private key on the P-256 curve")
    return ECKey.import_key(private_key_pem)


def client_assertion(
    settings: ServiceTokenSettings, private_key_pem: str, now: float | None = None
) -> str:
    """A signed JWT that proves who we are to the token service (RFC 7523 section 2.2).

    The client ID is both issuer and subject, the token URL is the audience,
    and ``jti`` is new each time, so the service can refuse a replay.
    """
    issued = int(now if now is not None else time.time())
    claims = {
        "iss": settings.client_id,
        "sub": settings.client_id,
        "aud": str(settings.token_url),
        "jti": secrets.token_urlsafe(24),
        "iat": issued,
        "exp": issued + ASSERTION_LIFETIME_S,
    }
    header = {"alg": settings.signing_alg}
    if settings.key_id:
        header["kid"] = settings.key_id
    return jwt.encode(header, claims, signing_key(settings.signing_alg, private_key_pem))


def resource_urls(addresses: Iterable[str]) -> list[str]:
    """The ``resource`` values for a token used at these server addresses.

    Each is the server's canonical address (``egress.normalise_url``: lowercase
    scheme and host, no default port, no query, fragment or trailing ``/``), as
    RFC 8707 section 2 and the MCP authorization specification ask. Sorted and
    without repeats, so the same servers always give the same request.
    """
    return sorted({normalise_url(address) for address in addresses})


def build_request(
    settings: ServiceTokenSettings, client_secret: str, resources: Sequence[str]
) -> dict[str, Any]:
    """The keyword arguments for ``httpx2.AsyncClient.request``.

    ``client_secret`` is the private key with ``private_key_jwt``. ``resources``
    are the servers the token is for (``resource_urls``). One sign-in may serve
    several servers with one token, so each is sent, as RFC 8707 section 2
    allows. ``extra_fields`` can still set ``resource`` to something else.
    """
    names = settings.credential_names
    fields: dict[str, str | list[str]] = {}
    if settings.grant_type:
        fields["grant_type"] = settings.grant_type
    if settings.send_resource and resources:
        fields["resource"] = resources[0] if len(resources) == 1 else list(resources)
    fields.update(settings.extra_fields)
    headers = {"Accept": "application/json"}
    auth = None
    params: dict[str, str | list[str]] = {}
    match settings.send_credentials:
        case "basic":
            auth = httpx2.BasicAuth(settings.client_id, client_secret)
        case "headers":
            headers[names.id] = settings.client_id
            headers[names.secret] = client_secret
        case "form" | "json" | "query":
            fields[names.id] = settings.client_id
            fields[names.secret] = client_secret
        case "private_key_jwt":
            fields[names.id] = settings.client_id
            fields["client_assertion_type"] = ASSERTION_TYPE
            fields["client_assertion"] = client_assertion(settings, client_secret)
    request: dict[str, Any] = {
        "method": settings.method,
        "url": str(settings.token_url),
        "headers": headers,
        "auth": auth,
    }
    if settings.send_credentials == "query" or settings.method == "GET":
        params.update(fields)
        request["params"] = params
    elif settings.send_credentials == "json":
        request["json"] = fields
    else:
        request["data"] = fields
    return request


async def _read_capped(answer: httpx2.Response) -> bytes | None:
    """The answer's body, or ``None`` if it is larger than ``MAX_ANSWER_BYTES``.

    An error answer is cut at the limit instead, because only its start is shown.
    """
    content = bytearray()
    async for chunk in answer.aiter_bytes():
        content += chunk
        if len(content) > MAX_ANSWER_BYTES:
            return bytes(content) if answer.status_code >= 300 else None
    return bytes(content)


async def fetch_token(
    settings: ServiceTokenSettings, client_secret: Secret, resources: Sequence[str]
) -> Fetched:
    """Ask the token service for a new token, within 10 seconds.

    ``client_secret`` is the private key with ``private_key_jwt``.
    """
    try:
        request = build_request(settings, client_secret.reveal(), resources)
    except ValueError as error:  # a stored key that can't sign
        raise FetchError(f"can't sign the client assertion: {error}") from None
    assertion = (request.get("data") or request.get("params") or {}).get("client_assertion")
    redact = Redactor([client_secret.reveal(), settings.client_id, assertion or ""])
    try:
        async with (
            http_client(timeout=FETCH_TIMEOUT_S, verify=ssl_context(settings.ca_pem)) as c,
            c.stream(**request) as answer,
        ):
            content = await _read_capped(answer)
    except httpx2.HTTPError as error:
        raise FetchError(redact.text(f"can't reach the token service: {error}")) from None
    now = datetime.now(UTC)
    if answer.status_code >= 300:
        text = redact.text(content[:300].decode("utf-8", "replace"))
        refused = answer.status_code in (400, 401, 403)
        raise FetchError(
            f"the token service answered {answer.status_code}: {text}", refused=refused
        )
    if content is None:
        raise FetchError(f"the token service's answer is larger than {MAX_ANSWER_BYTES} bytes")
    try:
        body = json.loads(content)
    except ValueError:
        raise FetchError("the token service didn't answer with JSON") from None
    try:
        return read_answer(settings, body, now)
    except FetchError as error:
        raise FetchError(redact.text(str(error))) from None
