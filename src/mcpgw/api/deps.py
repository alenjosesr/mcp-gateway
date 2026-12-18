"""Shared pieces of the admin API: the process state, the database session and the login check.

Why this exists: every admin endpoint must check the same three things
(ADR section 21): a valid UI session cookie (never a key or token made for
``/mcp``), a required header on every change, and, if the browser sent one,
an ``Origin`` that is our own UI. Together with ``SameSite=Strict`` cookies
this stops another website from using an admin's browser.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.health import HealthChecker
from mcpgw.identity import LoginThrottle, session_user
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


async def current_admin(
    request: Request, session: Annotated[AsyncSession, Depends(db_session)]
) -> str:
    """The logged-in admin. Only the session cookie counts; Authorization headers are ignored."""
    state = control(request)
    check_origin(request, state.settings.ui_url)
    user = await session_user(session, request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(401, "Please log in.")
    return user


Session = Annotated[AsyncSession, Depends(db_session)]
Admin = Annotated[str, Depends(current_admin)]
State = Annotated[ControlState, Depends(control)]
