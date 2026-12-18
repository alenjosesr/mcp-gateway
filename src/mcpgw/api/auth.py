"""Logging in to the UI: the company login, the local admin, first-time setup and logout.

Two ways in, both ending in the same kind of session (``mcpgw.identity``):

* **The company login** (``mcpgw.console_login``), when
  ``MCPGW_UI_OIDC_CLIENT_ID`` is set. ``/api/auth/oidc/start`` sends the
  browser to the login; ``/api/auth/oidc/callback`` is where it comes back.
  Both are plain links and redirects, so the login page needs no script for
  them. Any refusal goes back to ``/login?error=<code>``, which the login page
  explains; no refusal creates a session.
* **The local admin's password**, which always stays: it is the way in when
  the company login is down, together with ``mcpgw admin-link``.
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from mcpgw import identity
from mcpgw.api.deps import (
    SESSION_COOKIE,
    ControlState,
    Session,
    State,
    check_origin,
    live_session,
)
from mcpgw.console_login import FLOW_COOKIE, FLOW_PATH, FLOW_S, LoginRefused
from mcpgw.db.models import AdminUser, UiSession

router = APIRouter(prefix="/api/auth", tags=["auth"])
log = logging.getLogger("mcpgw.console_login")


class AuthState(BaseModel):
    """What the UI needs before showing anything."""

    setup_needed: bool
    user: str | None
    #: The person's name for the sidebar; the local admin's is ``admin``.
    display_name: str | None = None
    role: Literal["admin", "viewer"] | None = None
    method: Literal["password", "oidc"] | None = None
    #: The name on the "Sign in with ..." button; ``None`` when company login is off.
    company_login: str | None = None


class SetupIn(BaseModel):
    """Set the admin password with the one-time link's token."""

    token: str
    password: str


class LoginIn(BaseModel):
    """Username and password."""

    username: str
    password: str


class LogoutOut(BaseModel):
    """``logout_url``: where to end the company login's session too, if it supports that."""

    ok: bool
    logout_url: str | None = None


def _secure(state: ControlState) -> bool:
    return (state.settings.ui_url or "").startswith("https")


def _set_cookie(response: Response, token: str, secure: bool) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=secure,
        max_age=identity.SESSION_HOURS * 3600,
        path="/",
    )


def _auth_state(state: ControlState, setup_needed: bool, row: UiSession | None) -> AuthState:
    return AuthState(
        setup_needed=setup_needed,
        user=row.username if row else None,
        display_name=(row.display_name or row.username) if row else None,
        role=("admin" if row.role == "admin" else "viewer") if row else None,
        method=("oidc" if row.method == "oidc" else "password") if row else None,
        company_login=state.console.name if state.console else None,
    )


def _local_admin(state: ControlState, user: str) -> AuthState:
    return _auth_state(
        state, False, UiSession(username=user, role="admin", method="password", display_name=user)
    )


@router.get("/state")
async def auth_state(request: Request, session: Session, state: State) -> AuthState:
    """Whether the admin password is set, who is logged in, and whether company login is on."""
    admin = await session.get(AdminUser, 1)
    row = await live_session(request, session)
    return _auth_state(state, admin is None or admin.password_hash is None, row)


@router.post("/setup")
async def setup(
    body: SetupIn, request: Request, response: Response, session: Session, state: State
) -> AuthState:
    """Use the one-time link to set the password, and log in."""
    check_origin(request, state.settings.ui_url)
    try:
        user = await identity.use_admin_link(session, body.token, body.password)
    except identity.LoginError as error:
        raise HTTPException(400, str(error)) from None
    await identity.end_all_sessions(session)
    token = await identity.start_session(session, user)
    await session.commit()
    _set_cookie(response, token, _secure(state))
    return _local_admin(state, user)


@router.post("/login")
async def login(
    body: LoginIn, request: Request, response: Response, session: Session, state: State
) -> AuthState:
    """Log in with the local admin's password: the way in when the company login is down."""
    check_origin(request, state.settings.ui_url)
    try:
        user = await identity.check_password(
            session,
            body.username,
            body.password,
            throttle=state.login_throttle,
            address=request.client.host if request.client else "unknown",
        )
    except identity.TooManyAttempts as error:
        raise HTTPException(429, str(error), headers={"Retry-After": str(error.wait_s)}) from None
    except identity.LoginError as error:
        raise HTTPException(401, str(error)) from None
    token = await identity.start_session(session, user)
    await session.commit()
    _set_cookie(response, token, _secure(state))
    return _local_admin(state, user)


@router.post("/logout")
async def logout(request: Request, response: Response, session: Session, state: State) -> LogoutOut:
    """End this UI session; for a company login, also say where to end the login's session."""
    check_origin(request, state.settings.ui_url)
    cookie = request.cookies.get(SESSION_COOKIE)
    row = await identity.session_row(session, cookie)
    await identity.end_session(session, cookie)
    await session.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    logout_url = None
    if row is not None and row.method == "oidc" and state.console:
        logout_url = state.console.logout_url()
    return LogoutOut(ok=True, logout_url=logout_url)


def _back_to_login(state: ControlState, code: str) -> RedirectResponse:
    response = RedirectResponse(f"/login?error={code}", status_code=303)
    response.delete_cookie(FLOW_COOKIE, path=FLOW_PATH, secure=_secure(state), httponly=True)
    return response


@router.get("/oidc/start", include_in_schema=False)
async def oidc_start(state: State) -> RedirectResponse:
    """Send the browser to the company login, with this sign-in's state in a short cookie."""
    if state.console is None:
        raise HTTPException(404, "Company login for the console is not set up.")
    try:
        url, flow = await state.console.start()
    except LoginRefused as refused:
        return _back_to_login(state, refused.code)
    response = RedirectResponse(url, status_code=303)
    # Lax, not Strict: the cookie must come back on the login's redirect, a
    # top-level navigation from another site. Only the two flow endpoints see it.
    response.set_cookie(
        FLOW_COOKIE,
        flow,
        max_age=FLOW_S,
        path=FLOW_PATH,
        httponly=True,
        samesite="lax",
        secure=_secure(state),
    )
    return response


@router.get("/oidc/callback", include_in_schema=False)
async def oidc_callback(request: Request, session: Session, state: State) -> RedirectResponse:
    """Where the company login sends the browser back: check everything, then log in."""
    if state.console is None:
        raise HTTPException(404, "Company login for the console is not set up.")
    try:
        person = await state.console.finish(
            dict(request.query_params), request.cookies.get(FLOW_COOKIE)
        )
    except LoginRefused as refused:
        if refused.code == "refused":  # cancelled at the login, or refused there
            log.info("Console sign-in cancelled: %s", refused)
        elif refused.code != "no-access":  # that one is logged with the person's name
            log.warning("Console sign-in failed (%s): %s", refused.code, refused)
        return _back_to_login(state, refused.code)
    token = await identity.start_session(
        session,
        person.username,
        role=person.role,
        method="oidc",
        display_name=person.display_name,
        roles_digest=state.console.digest,
    )
    await session.commit()
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(FLOW_COOKIE, path=FLOW_PATH, secure=_secure(state), httponly=True)
    _set_cookie(response, token, _secure(state))
    return response
