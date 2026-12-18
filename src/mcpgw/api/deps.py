"""Shared pieces of the admin API: the process state, the database session and the login check.

Why this exists: every admin endpoint must check the same three things
(ADR section 21): a valid UI session cookie (never a key or token made for
``/mcp``), a required header on every change, and, if the browser sent one,
an ``Origin`` that is our own UI. Together with ``SameSite=Strict`` cookies
this stops another website from using an admin's browser.

Who is asking is a ``Principal`` with a role (ADR section 15, "Who can do
what"). Endpoints say what they need, never how it was proven:

* ``Viewer`` (``current_viewer``): anyone logged in; for reads that hold no secret.
* ``Editor`` (``current_editor``): may change things; every POST, PUT, PATCH
  and DELETE. ``tests/unit/test_routes.py`` fails for a route that forgets it.

A new kind of credential only adds a way to resolve a ``Principal`` in
``current_principal``; no endpoint changes. **Admin keys** (``mgwa_…``, made in
Settings for pipelines) are the one such kind so far:

* ``current_principal`` reads ``Authorization: Bearer`` only for a value with
  the admin-key prefix. App keys (``mgw_…``), company tokens and anything else
  in that header are never looked up; those requests need the cookie.
* An admin key works only on the pipeline endpoints, which ask for
  ``AdminKey`` (``current_admin_key``): ``/api/apply``, ``/api/propose``,
  ``/api/export`` and ``/api/whoami``. ``current_viewer`` and
  ``current_editor`` refuse it, so it never reaches the UI's routes, such as
  approving tools, settings or keys. ``tests/unit/test_routes.py`` checks both.
* A key with ``apply`` or ``propose`` is an editor for its own source only;
  the pipeline endpoints check the source and the permission. A ``plan`` key
  is a viewer that may make dry runs.
* A browser never sends this header by itself, so admin-key requests need no
  CSRF header or ``Origin`` check.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from mcpgw.console_login import ConsoleLogin
from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.models import UiSession
from mcpgw.health import HealthChecker
from mcpgw.identity import ADMIN_KEY_PREFIX, LoginThrottle, admin_key, session_row
from mcpgw.registry.holder import SnapshotHolder
from mcpgw.settings import Settings
from mcpgw.sign_in.renewal import TokenKeeper

SESSION_COOKIE = "mcpgw_session"
CSRF_HEADER = "x-mcpgw-csrf"
_SAFE = {"GET", "HEAD", "OPTIONS"}
_LOCAL = ("localhost", "127.0.0.1", "[::1]")
_DEFAULT_PORTS = {"http": 80, "https": 443}


@dataclass
class ControlState:
    """Everything the control role holds in one process."""

    settings: Settings
    db: Database
    vault: Vault
    keeper: TokenKeeper
    holder: SnapshotHolder
    checker: HealthChecker
    #: Company login for the console; ``None`` when it isn't set up.
    console: ConsoleLogin | None = None
    login_throttle: LoginThrottle = field(default_factory=LoginThrottle)


def control(request: Request) -> ControlState:
    """The control state of this process."""
    return request.app.state.control


async def db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One database session per request, committed by the endpoint."""
    async with control(request).db.session() as session:
        yield session


def _origin(url: str) -> tuple[str, str, int | None]:
    """Scheme, host and port of a URL, with the default port filled in."""
    parts = urlsplit(url.lower())
    host = parts.hostname or ""
    host = f"[{host}]" if ":" in host else host
    try:
        port = parts.port or _DEFAULT_PORTS.get(parts.scheme)
    except ValueError:
        port = None
    return parts.scheme, host, port


def ui_origins(ui_url: str) -> set[tuple[str, str, int | None]]:
    """The origins our UI is served from: the UI address, plus its local aliases.

    On a laptop the same UI is reached as localhost, 127.0.0.1 or [::1]; all
    three are the same machine and the same port, so all three count.
    """
    scheme, host, port = _origin(ui_url)
    if host in _LOCAL:
        return {(scheme, alias, port) for alias in _LOCAL}
    return {(scheme, host, port)}


def check_origin(request: Request, ui_url: str) -> None:
    """Refuse changes from other websites.

    The ``Origin`` must be the UI's own scheme, host and port. Another port on
    the same host, or ``http`` instead of ``https``, is another website.
    """
    if request.method in _SAFE:
        return
    if request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(403, "Missing the X-MCPGW-CSRF header that every change needs.")
    origin = request.headers.get("origin")
    if origin and _origin(origin) not in ui_origins(ui_url):
        raise HTTPException(403, "This request came from another website.")


Role = Literal["admin", "viewer"]


@dataclass(frozen=True)
class Principal:
    """Who is using the admin API, and what they may do.

    ``name`` goes into the change log. ``method`` says how they proved it:
    ``password`` (the local admin), ``oidc`` (the company login) or
    ``admin_key`` (a pipeline). Only admin keys have a ``source``,
    ``permissions`` and extra ``servers``.
    """

    name: str
    role: Role
    method: str
    display_name: str | None = None
    source: str | None = None
    permissions: frozenset[str] = frozenset()
    servers: tuple[str, ...] = ()
    key_id: uuid.UUID | None = None
    expires_at: datetime | None = None

    @property
    def can_edit(self) -> bool:
        """Whether this principal may change anything."""
        return self.role == "admin"


async def live_session(request: Request, session: AsyncSession) -> UiSession | None:
    """The session behind the cookie, unless it ended.

    A company login's session ends when the role settings it was made under
    change, or when company login for the console is switched off.
    """
    state = control(request)
    row = await session_row(session, request.cookies.get(SESSION_COOKIE))
    if row is not None and row.method != "password":
        if row.roles_digest != (state.console.digest if state.console else None):
            return None
    return row


_BEARER = {"WWW-Authenticate": "Bearer"}
#: Where an admin key works, for messages.
PIPELINE_PATHS = "/api/apply, /api/propose, /api/export and /api/whoami"


async def _admin_key_principal(session: AsyncSession, key: str) -> Principal:
    """The principal of a presented admin key, or 401. Notes when it was last used."""
    row = await admin_key(session, key)
    if row is None:
        raise HTTPException(
            401,
            "This admin key is unknown or was revoked; this endpoint needs an admin key "
            "(mgwa_…) made in Settings.",
            headers=_BEARER,
        )
    now = datetime.now(UTC)
    if row.expires_at <= now:
        raise HTTPException(
            401,
            f"This admin key expired on {row.expires_at:%Y-%m-%d}. Make a new one in Settings.",
            headers=_BEARER,
        )
    row.last_used_at = now
    await session.commit()
    permissions = frozenset(row.permissions or [])
    return Principal(
        name=f"admin key {row.name or row.prefix} ({row.source})",
        role="admin" if permissions & {"apply", "propose"} else "viewer",
        method="admin_key",
        source=row.source,
        permissions=permissions,
        servers=tuple(row.servers or ()),
        key_id=row.id,
        expires_at=row.expires_at,
    )


async def current_principal(
    request: Request, session: Annotated[AsyncSession, Depends(db_session)]
) -> Principal:
    """Who is asking: the session cookie, or a bearer admin key.

    The ``Authorization`` header is read only for an admin key (``mgwa_…``);
    any other value there is ignored, so an app key or a company token made
    for ``/mcp`` can never stand in for a login.
    """
    header = request.headers.get("authorization", "")
    scheme, _, given = header.partition(" ")
    given = given.strip()
    if scheme.lower() == "bearer" and given.startswith(ADMIN_KEY_PREFIX):
        return await _admin_key_principal(session, given)
    check_origin(request, control(request).settings.ui_url)
    row = await live_session(request, session)
    if row is None:
        if header:
            raise HTTPException(
                401,
                "Please log in. An Authorization header works only with an admin key "
                f"(mgwa_…), and only on {PIPELINE_PATHS}; app keys and company tokens "
                "are for /mcp.",
                headers=_BEARER,
            )
        raise HTTPException(401, "Please log in.")
    return Principal(
        name=row.username,
        role="admin" if row.role == "admin" else "viewer",  # fail closed
        method=row.method,
        display_name=row.display_name,
    )


def _not_an_admin_key(principal: Principal) -> None:
    if principal.method == "admin_key":
        raise HTTPException(
            403, f"Admin keys work only for mcpgw apply, propose and export ({PIPELINE_PATHS})."
        )


async def current_viewer(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    """Anyone logged in to the UI, admin or viewer: for reads that hold no secret."""
    _not_an_admin_key(principal)
    return principal


async def current_editor(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    """Someone who may change things: every POST, PUT, PATCH and DELETE needs this."""
    _not_an_admin_key(principal)
    if not principal.can_edit:
        raise HTTPException(403, "Viewers can't change this. Ask an admin of this gateway.")
    return principal


async def current_admin_key(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    """A pipeline's admin key: the only principal the pipeline endpoints accept.

    The endpoints check the key's source and permissions themselves.
    """
    if principal.method != "admin_key":
        raise HTTPException(
            401, "This endpoint needs an admin key (mgwa_…) made in Settings.", headers=_BEARER
        )
    return principal


Session = Annotated[AsyncSession, Depends(db_session)]
Viewer = Annotated[Principal, Depends(current_viewer)]
Editor = Annotated[Principal, Depends(current_editor)]
AdminKey = Annotated[Principal, Depends(current_admin_key)]
State = Annotated[ControlState, Depends(control)]
