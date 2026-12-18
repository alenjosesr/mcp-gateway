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

A new kind of credential (such as admin keys) only adds a way to resolve a
``Principal`` in ``current_principal``; no endpoint changes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from mcpgw.console_login import ConsoleLogin
from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.models import UiSession
from mcpgw.health import HealthChecker
from mcpgw.identity import LoginThrottle, session_row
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
    ``password`` (the local admin) or ``oidc`` (the company login).
    """

    name: str
    role: Role
    method: str
    display_name: str | None = None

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


async def current_principal(
    request: Request, session: Annotated[AsyncSession, Depends(db_session)]
) -> Principal:
    """Who is logged in. Only the session cookie counts; Authorization headers are ignored."""
    check_origin(request, control(request).settings.ui_url)
    row = await live_session(request, session)
    if row is None:
        raise HTTPException(401, "Please log in.")
    return Principal(
        name=row.username,
        role="admin" if row.role == "admin" else "viewer",  # fail closed
        method=row.method,
        display_name=row.display_name,
    )


async def current_viewer(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    """Anyone logged in, admin or viewer: for reads that hold no secret."""
    return principal


async def current_editor(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    """Someone who may change things: every POST, PUT, PATCH and DELETE needs this."""
    if not principal.can_edit:
        raise HTTPException(403, "Viewers can't change this. Ask an admin of this gateway.")
    return principal


Session = Annotated[AsyncSession, Depends(db_session)]
Viewer = Annotated[Principal, Depends(current_viewer)]
Editor = Annotated[Principal, Depends(current_editor)]
State = Annotated[ControlState, Depends(control)]
