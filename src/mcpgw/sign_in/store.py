"""Saving sign-ins: checking secrets, sealing them with their destinations, and binding servers.

Why this exists: ADR sections 8 and 9.

* Secrets are trimmed and checked on save; a line break at the end of a pasted
  key is the most common mistake.
* Secrets are encrypted together with the places they may be sent to. When a
  token URL changes, the secret must be entered again. When a server address
  changes, or another server joins, a sent secret must be entered again and a
  fetched token needs an admin to confirm the new address.
* Saving a sign-in throws away its current token, so "Test again" never keeps
  using a token without the scope that was just added.
* Private keys (for signed assertions and client certificates) are checked
  on save: the right kind for the algorithm, and the key that belongs to the
  certificate. Files named by a sign-in must be in the secrets folder now.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from mcpgw import secret_files
from mcpgw.crypto import Vault
from mcpgw.db.models import Server, ServerCopy, SignIn, SignInToken
from mcpgw.registry.snapshot import TOKEN_TYPES
from mcpgw.sign_in.service_token import signing_key
from mcpgw.sign_in.types import parse_settings, secret_fields, to_store
from mcpgw.tls import check_client_certificate

# lock_not_available and query_canceled: the request's lock or statement limit ran out.
_WAITED_TOO_LONG = {"55P03", "57014"}


class SignInProblem(ValueError):
    """The sign-in can't be saved as given. The message says what to fix."""


def readable(error: ValidationError) -> str:
    """One short line per problem: ``token_url: Field required``."""
    parts = []
    for item in error.errors():
        where = ".".join(str(p) for p in item["loc"][2:]) or "settings"
        parts.append(f"{where}: {item['msg'].removeprefix('Value error, ')}")
    return "; ".join(parts)


#: Secrets that are PEM text, where line breaks belong.
_MULTILINE = {"private_key", "client_key"}


def check_keys(settings: Any, values: dict[str, str]) -> None:
    """Refuse a private key that can't sign, or that doesn't belong to the client certificate."""
    try:
        if "private_key" in values:
            signing_key(settings.signing_alg, values["private_key"])
        if settings.client_cert_pem and "client_key" in values:
            check_client_certificate(settings.client_cert_pem, values["client_key"])
    except ValueError as error:
        raise SignInProblem(f"{str(error)[:1].upper()}{str(error)[1:]}.") from None


def check_files(settings: Any) -> None:
    """Files a sign-in names must be in the secrets folder already, so typos show on save."""
    names = [getattr(settings, "path", None), settings.client_cert_file, settings.client_key_file]
    for name in filter(None, names):
        try:
            secret_files.resolve(name)
        except secret_files.SecretFileError as error:
            raise SignInProblem(f"{str(error)[:1].upper()}{str(error)[1:]}.") from None


def _header_secrets(settings: Any, secrets: dict[str, str]) -> dict[str, str]:
    """Take the secret header values out of ``secrets``, trimmed and checked."""
    headers: dict[str, str] = {}
    for header in settings.extra_headers:
        if header.secret:
            raw = secrets.pop(f"header:{header.name}", None)
            if raw is None or not str(raw).strip():
                raise SignInProblem(f"The value of the secret header {header.name} is required.")
            if any(c in str(raw) for c in "\r\n"):
                raise SignInProblem(
                    f"The value of the secret header {header.name} contains a line break."
                )
            headers[header.name] = str(raw).strip()
    return headers


def clean_secrets(
    kind: str, settings: Any, secrets: dict[str, str] | None, *, client_key: bool = True
) -> dict[str, Any]:
    """Trim and check secret values. Returns {"values": {...}, "headers": {...}}.

    ``client_key=False`` leaves out a pasted client certificate's key, for
    re-entering only the secrets that are sent (``bind_server``).
    """
    del kind  # the settings say which secrets are needed
    secrets = dict(secrets or {})
    values: dict[str, str] = {}
    for field in secret_fields(settings):
        if field == "client_key" and not client_key:
            continue
        raw = secrets.pop(field, None)
        if raw is None or not str(raw).strip():
            raise SignInProblem(f"The {field.replace('_', ' ')} is required.")
        value = str(raw).strip()
        if field not in _MULTILINE and any(c in value for c in "\r\n"):
            raise SignInProblem(f"The {field.replace('_', ' ')} contains a line break.")
        values[field] = value
    check_keys(settings, values)
    headers = _header_secrets(settings, secrets)
    if secrets:
        raise SignInProblem(f"Unknown secret fields: {', '.join(sorted(secrets))}")
    return {"values": values, "headers": headers}


async def server_urls(session: AsyncSession, names: list[str]) -> dict[str, str]:
    """The current address of each named server (one copy per server in release 1)."""
    rows = await session.execute(
        select(Server.name, ServerCopy.url)
        .join(ServerCopy, ServerCopy.server_id == Server.id)
        .where(Server.name.in_(names))
    )
    return {name: url for name, url in rows.all()}


async def save(
    session: AsyncSession,
    vault: Vault,
    *,
    row: SignIn | None,
    name: str,
    kind: str,
    settings_in: dict,
    secrets: dict[str, str] | None,
    used_by: list[str],
) -> SignIn:
    """Create or change a sign-in. ``secrets`` None keeps the stored ones, if allowed."""
    try:
        settings = parse_settings({**settings_in, "type": kind})
    except ValidationError as error:
        raise SignInProblem(readable(error)) from None
    old_blob = vault.decrypt_json(row.secret) if row is not None and row.secret else None
    if row is not None and row.type != kind and secrets is None:
        raise SignInProblem("Changing the type needs the secrets again.")
    token_url = str(settings.token_url) if kind == "service_token" else None
    check_files(settings)
    if secrets is None and old_blob is not None:
        if kind == "service_token" and old_blob.get("bound", {}).get("token_url") != token_url:
            what = "private key" if "private_key" in secret_fields(settings) else "client secret"
            raise SignInProblem(f"The token URL changed. Enter the {what} again.")
        sealed = {k: dict(old_blob.get(k, {})) for k in ("values", "headers")}
        bound_servers = dict(old_blob.get("bound", {}).get("servers", {}))
        wanted = {h.name for h in settings.extra_headers if h.secret}
        if wanted - set(sealed["headers"]):
            raise SignInProblem("A new secret header needs its value.")
        needed = secret_fields(settings)
        if missing := [f for f in needed if f not in sealed["values"]]:
            raise SignInProblem(f"The {missing[0].replace('_', ' ')} is required.")
        # A secret the settings no longer need (a removed client certificate) is dropped.
        sealed["values"] = {k: v for k, v in sealed["values"].items() if k in needed}
        check_keys(settings, sealed["values"])
    else:
        sealed = clean_secrets(kind, settings, secrets)
        bound_servers = await server_urls(session, used_by)
    # Servers that leave the sign-in lose their binding.
    bound_servers = {k: v for k, v in bound_servers.items() if k in used_by}
    blob = {**sealed, "bound": {"token_url": token_url, "servers": bound_servers}}
    data, min_format = to_store(settings)
    if row is None:
        row = SignIn(name=name, type=kind)
        session.add(row)
    row.type, row.settings, row.used_by = kind, data, sorted(set(used_by))
    row.min_format = min_format
    row.secret = vault.encrypt_json(blob)
    row.updated_at = datetime.now(UTC)
    await session.flush()
    await drop_token(session, row)
    return row


async def drop_token(session: AsyncSession, row: SignIn) -> None:
    """Delete the sign-in's token row, so the next call fetches with the new settings.

    A renewal holds that row locked while it waits for the token service (up to
    10 s), longer than a request may wait. Then the lock wait ends with
    Postgres's lock or statement timeout, which is said plainly instead of
    failing with a 500.
    """
    try:
        await session.execute(delete(SignInToken).where(SignInToken.sign_in_id == row.id))
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) not in _WAITED_TOO_LONG:
            raise
        raise SignInProblem(
            f"The token of {row.name} is being renewed right now. Save again in a few seconds."
        ) from None


async def bind_server(
    session: AsyncSession,
    vault: Vault,
    row: SignIn,
    server: str,
    url: str,
    secrets: dict[str, str] | None,
) -> None:
    """Let ``server`` at ``url`` use this sign-in.

    A fetched token only needs the admin's confirmation (this call). A secret
    that is sent as it is must be entered again, so a changed address can't
    quietly receive it.
    """
    blob = vault.decrypt_json(row.secret) if row.secret else {"values": {}, "headers": {}}
    settings = parse_settings({**row.settings, "type": row.type})
    sends_secret = row.type in ("fixed", "basic") or any(h.secret for h in settings.extra_headers)
    if sends_secret:
        if secrets is None:
            raise SignInProblem(
                f"The address of {server} is new for the sign-in {row.name}. "
                "Enter its secret again."
            )
        if row.type in TOKEN_TYPES:
            # The client secret or private key never reaches the server, only
            # the secret headers do: those are what confirm the new address.
            fresh = {"headers": _header_secrets(settings, dict(secrets))}
            stored = {"headers": blob.get("headers", {})}
        else:
            fresh = clean_secrets(row.type, settings, secrets, client_key=False)
            stored = {k: blob.get(k, {}) for k in ("values", "headers")}
            stored["values"] = {k: v for k, v in stored["values"].items() if k != "client_key"}
        if fresh != stored:
            raise SignInProblem(
                "The secret you entered doesn't match the stored one. To "
                "change it, edit the sign-in."
            )
    bound = blob.setdefault("bound", {})
    bound.setdefault("servers", {})[server] = url
    if row.type == "service_token":
        bound["token_url"] = bound.get("token_url") or str(settings.token_url)
    row.used_by = sorted({*(row.used_by or []), server})
    row.secret = vault.encrypt_json(blob)
    row.updated_at = datetime.now(UTC)


def unbind_server(vault: Vault, row: SignIn, server: str) -> None:
    """Stop ``server`` from using this sign-in: drop its name and its bound address.

    Used when a server is deleted or moved to another sign-in, so ``used_by``
    stays true and an old address can't receive the secret again.
    """
    if row.secret:
        blob = vault.decrypt_json(row.secret)
        blob.get("bound", {}).get("servers", {}).pop(server, None)
        row.secret = vault.encrypt_json(blob)
    row.used_by = sorted(set(row.used_by or []) - {server})
    row.updated_at = datetime.now(UTC)
