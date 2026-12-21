"""Sign-ins: which secrets we hold, who uses them, and which ones are failing."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from mcpgw.api.deps import ControlState, Editor, Session, State, Viewer
from mcpgw.crypto import Secret
from mcpgw.db.models import Server, SignIn, SignInToken
from mcpgw.egress import EgressDenied, check_url
from mcpgw.names import check_name
from mcpgw.registry.changes import record
from mcpgw.registry.snapshot import _sign_in
from mcpgw.sign_in import store
from mcpgw.sign_in.headers import sign
from mcpgw.sign_in.renewal import SignInFailed, resources
from mcpgw.sign_in.service_token import (
    Fetched,
    FetchError,
    credential,
    fetch_token,
    resource_urls,
)
from mcpgw.sign_in.types import ServiceTokenSettings, form_schemas, parse_settings

router = APIRouter(prefix="/api/sign-ins", tags=["sign-ins"])


class SignInIn(BaseModel):
    """A new sign-in."""

    name: str
    type: str
    settings: dict = Field(default_factory=dict)
    secrets: dict[str, str] | None = None
    used_by: list[str] = Field(default_factory=list)


class SignInPatch(BaseModel):
    """Changes. ``secrets`` replaces the stored secrets, after a successful test."""

    settings: dict | None = None
    secrets: dict[str, str] | None = None
    used_by: list[str] | None = None


def _warnings(row: SignIn) -> list[str]:
    out = []
    try:
        settings = parse_settings({**row.settings, "type": row.type})
        out += getattr(settings, "warns", [])
    except ValueError:
        out.append("The stored settings can't be read.")
    if row.type == "none":
        out.append("No sign-in: anyone who can reach the server can call it.")
    if len(row.used_by or []) > 1:
        out.append(
            "This sign-in opens several servers. Each of them could use it against the others."
        )
    return out


@router.get("/types")
async def sign_in_types(_: Viewer) -> dict:
    """The settings form of each type, generated from its settings model."""
    return form_schemas()


@router.get("")
async def list_sign_ins(session: Session, _: Viewer) -> list[dict]:
    """Every sign-in, without secrets, with its token state."""
    rows = (await session.scalars(select(SignIn).order_by(SignIn.name))).all()
    tokens = {t.sign_in_id: t for t in (await session.scalars(select(SignInToken))).all()}
    out = []
    for r in rows:
        t = tokens.get(r.id)
        out.append(
            {
                "name": r.name,
                "type": r.type,
                "settings": r.settings,
                "used_by": r.used_by,
                "source": r.source,
                "updated_at": r.updated_at,
                "warnings": _warnings(r),
                "token": {
                    "expires_at": t.expires_at,
                    "failures": t.failures,
                    "last_error": t.last_error,
                    "next_attempt_at": t.next_attempt_at,
                }
                if t
                else None,
            }
        )
    return out


async def _fetch_allowed(
    state: ControlState,
    settings: ServiceTokenSettings,
    client_secret: Secret,
    for_servers: list[str],
) -> Fetched:
    """Fetch a token, but only from an allowed token URL (ADR section 21).

    Why: Test runs on an admin's request, and its answer is shown. Without the
    allowed-hosts check it could make the gateway call any address, such as
    cloud metadata, and show the start of the reply.
    """
    await check_url(
        str(settings.token_url),
        state.holder.current.hosts if state.holder.current else {},
        local_setup=state.settings.local_setup,
    )
    return await fetch_token(settings, client_secret, for_servers)


async def _test_new_secret(
    session, state, kind: str, settings: dict, secrets: dict | None, used_by: list[str]
) -> None:
    """Test a token sign-in before it replaces the old one. If the test fails, nothing changes.

    The token is asked for the servers the saved sign-in will be bound to.
    """
    if kind != "service_token" or secrets is None:
        return
    for_servers = resource_urls((await store.server_urls(session, used_by)).values())
    parsed = parse_settings({**settings, "type": kind})
    cleaned = store.clean_secrets(kind, parsed, secrets)
    try:
        secret = credential(parsed, {k: Secret(v) for k, v in cleaned["values"].items()})
        await _fetch_allowed(state, parsed, secret, for_servers)
    except (FetchError, EgressDenied) as error:
        raise HTTPException(
            400, f"The new secret didn't work, so the old one stays: {error}"
        ) from None


@router.post("", status_code=201)
async def add_sign_in(body: SignInIn, session: Session, state: State, user: Editor) -> dict:
    """Create a sign-in."""
    try:
        check_name("Sign-in", body.name)
        if await session.scalar(select(SignIn).where(SignIn.name == body.name)):
            raise HTTPException(409, f"A sign-in called {body.name} already exists.")
        await store.save(
            session,
            state.vault,
            row=None,
            name=body.name,
            kind=body.type,
            settings_in=body.settings,
            secrets=body.secrets,
            used_by=body.used_by,
        )
    except (store.SignInProblem, ValueError) as problem:
        raise HTTPException(400, str(problem)) from None
    await record(
        session,
        actor=user.name,
        action="create",
        kind="sign_in",
        name=body.name,
        after={"type": body.type, "used_by": body.used_by},
    )
    await session.commit()
    return {"name": body.name}


@router.patch("/{name}")
async def change_sign_in(
    name: str, body: SignInPatch, session: Session, state: State, user: Editor
) -> dict:
    """Change settings or secrets. Saving throws away the current token."""
    row = await session.scalar(select(SignIn).where(SignIn.name == name))
    if row is None:
        raise HTTPException(404, f"No sign-in is called {name}.")
    if row.source != "ui":
        raise HTTPException(409, f"This sign-in comes from the file source {row.source}.")
    settings = body.settings if body.settings is not None else row.settings
    stored = dict(row.settings)
    used_by = body.used_by if body.used_by is not None else row.used_by
    try:
        await _test_new_secret(session, state, row.type, settings, body.secrets, used_by)
        await store.save(
            session,
            state.vault,
            row=row,
            name=name,
            kind=row.type,
            settings_in=settings,
            secrets=body.secrets,
            used_by=used_by,
        )
    except (store.SignInProblem, ValueError) as problem:
        raise HTTPException(400, str(problem)) from None
    await record(
        session,
        actor=user.name,
        action="update",
        kind="sign_in",
        name=name,
        after={"settings": body.settings is not None, "secrets": body.secrets is not None},
    )
    if row.settings != stored and not state.settings.local_setup:
        # New settings make it another sign-in (a new secret is a rotation): accept ends.
        accepting = await session.scalars(
            select(Server).where(Server.sign_in_id == row.id, Server.on_change == "accept")
        )
        for server in accepting.all():
            server.on_change = "review"
            await record(
                session,
                actor=user.name,
                action="update",
                kind="server",
                name=server.name,
                before={"on_change": "accept"},
                after={
                    "on_change": "review",
                    "why": f"auto-accept switched off: sign-in {name} changed by {user.name}",
                },
            )
    await session.commit()
    return {"ok": True}


@router.post("/{name}/test")
async def test_sign_in(name: str, session: Session, state: State, _: Editor) -> dict:
    """Fetch a token now (token sign-ins only), without storing it."""
    row = await session.scalar(select(SignIn).where(SignIn.name == name))
    if row is None:
        raise HTTPException(404, f"No sign-in is called {name}.")
    snap = _sign_in(row, state.vault)
    if snap.type != "service_token":
        # Reads the token file and the client certificate, as a call would.
        try:
            await sign(snap, state.keeper)
        except SignInFailed as error:
            return {"ok": False, "text": f"{str(error)[:1].upper()}{str(error)[1:]}."}
        if snap.type == "token_file":
            return {"ok": True, "text": f"Read a token from {snap.settings.path}."}
        return {"ok": True, "text": "Nothing to fetch for this type. Test a server that uses it."}
    try:
        fetched = await _fetch_allowed(
            state, snap.settings, credential(snap.settings, snap.values), resources(snap)
        )
    except EgressDenied as error:
        return {"ok": False, "text": f"The token URL is not allowed: {error}"}
    except FetchError as error:
        return {"ok": False, "text": str(error)}
    return {"ok": True, "text": f"Got a token that expires at {fetched.expires_at.isoformat()}"}


@router.delete("/{name}")
async def delete_sign_in(name: str, session: Session, user: Editor) -> dict:
    """Delete a sign-in that no server uses."""
    row = await session.scalar(select(SignIn).where(SignIn.name == name))
    if row is None:
        raise HTTPException(404, f"No sign-in is called {name}.")
    users = (await session.scalars(select(Server.name).where(Server.sign_in_id == row.id))).all()
    if users:
        raise HTTPException(409, f"Still used by: {', '.join(users)}.")
    await session.delete(row)
    await record(session, actor=user.name, action="delete", kind="sign_in", name=name)
    await session.commit()
    return {"ok": True}
