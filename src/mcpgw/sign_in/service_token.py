"""Fetch one token from a token service, whatever its field names.

Why this exists: this is the part where real token services differ most
(ADR section 8). One function builds the request from the settings and reads
the answer, so a new service needs settings, not code.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2

from mcpgw.crypto import Secret
from mcpgw.egress import http_client, ssl_context
from mcpgw.redact import Redactor
from mcpgw.sign_in.types import ServiceTokenSettings

FETCH_TIMEOUT_S = 10.0
#: A token answer is a small JSON object. Reading more lets a broken or hostile
#: token service fill the gateway's memory.
MAX_ANSWER_BYTES = 64 * 1024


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
    except (ValueError, TypeError):
        return None


def read_answer(settings: ServiceTokenSettings, body: Any, now: datetime) -> Fetched:
    """Find the token and its expiry in the service's JSON answer."""
    token = _dig(body, settings.response.token) if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        message = _dig(body, "error_description") or _dig(body, "error") or _dig(body, "message")
        hint = f": {message}" if message else ""
        raise FetchError(f"the answer has no token at '{settings.response.token}'{hint}")
    expires_at: datetime | None = None
    fields = settings.response
    if fields.expires_in and isinstance(_dig(body, fields.expires_in), int | float | str):
        expires_at = now + timedelta(seconds=float(_dig(body, fields.expires_in)))
    elif fields.expires_in_ms and _dig(body, fields.expires_in_ms) is not None:
        expires_at = now + timedelta(milliseconds=float(_dig(body, fields.expires_in_ms)))
    elif fields.expires_at and _dig(body, fields.expires_at):
        raw = _dig(body, fields.expires_at)
        expires_at = (
            datetime.fromtimestamp(float(raw), UTC)
            if isinstance(raw, int | float)
            else datetime.fromisoformat(str(raw))
        )
    expires_at = expires_at or _jwt_exp(token)
    expires_at = expires_at or now + timedelta(seconds=settings.default_lifetime_s)
    return Fetched(token=Secret(token), issued_at=now, expires_at=expires_at)


def build_request(
    settings: ServiceTokenSettings, client_secret: str, resource: str | None
) -> dict[str, Any]:
    """The keyword arguments for ``httpx2.AsyncClient.request``."""
    names = settings.credential_names
    fields: dict[str, str] = {}
    if settings.grant_type:
        fields["grant_type"] = settings.grant_type
    if settings.send_resource and resource:
        fields["resource"] = resource
    fields.update(settings.extra_fields)
    headers = {"Accept": "application/json"}
    auth = None
    params: dict[str, str] = {}
    match settings.send_credentials:
        case "basic":
            auth = httpx2.BasicAuth(settings.client_id, client_secret)
        case "headers":
            headers[names.id] = settings.client_id
            headers[names.secret] = client_secret
        case "form" | "json" | "query":
            fields[names.id] = settings.client_id
            fields[names.secret] = client_secret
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
    settings: ServiceTokenSettings, client_secret: Secret, resource: str | None
) -> Fetched:
    """Ask the token service for a new token, within 10 seconds."""
    redact = Redactor([client_secret.reveal(), settings.client_id])
    request = build_request(settings, client_secret.reveal(), resource)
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
