"""Logging in to the UI: first-time setup with the one-time link, login and logout."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from mcpgw import identity
from mcpgw.api.deps import SESSION_COOKIE, Session, State, check_origin
from mcpgw.db.models import AdminUser

router = APIRouter(prefix="/api/auth", tags=["auth"])


class AuthState(BaseModel):
    """What the UI needs before showing anything."""

    setup_needed: bool
    user: str | None


class SetupIn(BaseModel):
    """Set the admin password with the one-time link's token."""

    token: str
    password: str


class LoginIn(BaseModel):
    """Username and password."""

    username: str
    password: str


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


@router.get("/state")
async def auth_state(request: Request, session: Session) -> AuthState:
    """Whether the admin password is set, and who is logged in."""
    row = await session.get(AdminUser, 1)
    user = await identity.session_user(session, request.cookies.get(SESSION_COOKIE))
    return AuthState(setup_needed=row is None or row.password_hash is None, user=user)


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
    _set_cookie(response, token, state.settings.ui_url.startswith("https"))
    return AuthState(setup_needed=False, user=user)


@router.post("/login")
async def login(
    body: LoginIn, request: Request, response: Response, session: Session, state: State
) -> AuthState:
    """Log in with the admin password."""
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
    _set_cookie(response, token, state.settings.ui_url.startswith("https"))
    return AuthState(setup_needed=False, user=user)


@router.post("/logout")
async def logout(request: Request, response: Response, session: Session, state: State) -> dict:
    """End this UI session."""
    check_origin(request, state.settings.ui_url)
    await identity.end_session(session, request.cookies.get(SESSION_COOKIE))
    await session.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}
