"""Turn a sign-in into the HTTP headers and TLS settings for one request to a server.

Why this exists: the gateway and the health checks must sign in the same way,
so both call this one function. Adding a type means adding one ``case`` here
and one settings model in ``types.py``. The TLS settings (company authority,
client certificate) come from here too, because a client certificate is a
sign-in as much as a header is.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass

from mcpgw import secret_files
from mcpgw.registry.snapshot import SignInSnap
from mcpgw.sign_in.renewal import Cached, SignInFailed, TokenKeeper
from mcpgw.tls import TLS


@dataclass
class SignedRequest:
    """Headers to send, the token they carry (if any), every secret inside them, and TLS."""

    headers: dict[str, str]
    token: Cached | None
    secrets: list[str]
    tls: TLS | None = None


def _read(name: str, what: str) -> str:
    try:
        return secret_files.read(name)
    except secret_files.SecretFileError as error:
        raise SignInFailed(f"can't read the {what}: {error}") from None


def tls_for(sign_in: SignInSnap | None) -> TLS | None:
    """The company authority and client certificate of a sign-in, checked and ready to use.

    Certificate files are read again when the platform replaces them. A
    certificate that doesn't fit its key fails here, as a sign-in problem,
    and not later as an unclear connection error.
    """
    if sign_in is None:
        return None
    settings = sign_in.settings
    cert = key = None
    if settings.client_cert_file:
        cert = _read(settings.client_cert_file, "client certificate file")
        key = _read(settings.client_key_file, "client key file")
    elif settings.client_cert_pem:
        stored = sign_in.values.get("client_key")
        if stored is None:
            raise SignInFailed("the client certificate's key is missing. Enter it again")
        cert, key = settings.client_cert_pem, stored.reveal()
    tls = TLS(settings.ca_pem, cert, key)
    try:
        tls.context()
    except Exception as error:
        # Whatever the file holds (an encrypted key is a TypeError, an unknown
        # one UnsupportedAlgorithm), calls and health checks must see a sign-in
        # problem, not an unexpected error that stops a check round.
        reason = getattr(error, "reason", None) or type(error).__name__
        raise SignInFailed(f"the client certificate or its key can't be used ({reason})") from None
    return tls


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
    tls = tls_for(sign_in)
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
        case "token_file":
            value = _read(settings.path, "token file").strip()
            if not value:
                raise SignInFailed(f"the token file {settings.path} is empty")
            if any(ord(c) < 32 for c in value):
                raise SignInFailed(f"the token file {settings.path} holds more than one line")
            headers[settings.header] = settings.prefix + value
            secrets.append(value)
        case other:
            raise ValueError(f"unknown sign-in type {other!r}")
    if tls.key_pem:
        secrets.append(tls.key_pem)
    return SignedRequest(headers, token, secrets, tls)
