"""Turn a sign-in into the HTTP headers for one request to a server.

Why this exists: the gateway and the health checks must sign in the same way,
so both call this one function. Adding a type means adding one ``case`` here
and one settings model in ``types.py``.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass

from mcpgw.registry.snapshot import SignInSnap
from mcpgw.sign_in.renewal import Cached, TokenKeeper


@dataclass
class SignedRequest:
    """Headers to send, the token they carry (if any), and every secret inside them."""

    headers: dict[str, str]
    token: Cached | None
    secrets: list[str]


def _extra(sign_in: SignInSnap) -> dict[str, str]:
    out = {}
    for header in sign_in.settings.extra_headers:
        if header.secret:
            value = sign_in.header_secrets.get(header.name)
            if value is not None:
                out[header.name] = value.reveal()
        elif header.value is not None:
            out[header.name] = header.value
    return out


async def sign(
    sign_in: SignInSnap | None, keeper: TokenKeeper, token: Cached | None = None
) -> SignedRequest:
    """Build the headers. ``token`` overrides the keeper, for the retry after a 401."""
    if sign_in is None:
        return SignedRequest({}, None, [])
    headers = _extra(sign_in)
    secrets = sign_in.all_secrets()
    settings = sign_in.settings
    match sign_in.type:
        case "none":
            pass
        case "fixed":
            headers[settings.header] = settings.prefix + sign_in.values["value"].reveal()
        case "basic":
            raw = f"{settings.username}:{sign_in.values['password'].reveal()}"
            headers["Authorization"] = "Basic " + base64.b64encode(raw.encode()).decode()
            secrets.append(headers["Authorization"].removeprefix("Basic "))
        case "service_token":
            token = token or await keeper.get(sign_in)
            headers[settings.attach.header] = settings.attach.prefix + token.token.reveal()
            secrets.append(token.token.reveal())
        case other:
            raise ValueError(f"unknown sign-in type {other!r}")
    return SignedRequest(headers, token, secrets)
