"""Servers: add (saved as a draft from the first step), test, change, switch off and delete."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from mcpgw import approvals
from mcpgw.api.deps import Editor, Session, State, Viewer
from mcpgw.db.models import (
    AllowedHost,
    App,
    CopyTool,
    Rule,
    Server,
    ServerCopy,
    SignIn,
    SignInToken,
    ToolDefinition,
)
from mcpgw.egress import LOCAL_HOST_NAMES, host_of, normalise_url
from mcpgw.names import check_name
from mcpgw.registry import managed
from mcpgw.registry.changes import record
from mcpgw.registry.snapshot import TOKEN_TYPES, binding_problem
from mcpgw.registry.snapshot import _sign_in as sign_in_snap
from mcpgw.sign_in import store
from mcpgw.sign_in.types import parse_settings

router = APIRouter(prefix="/api/servers", tags=["servers"])


class SignInChoice(BaseModel):
    """How the new server signs in: a new sign-in, an existing one, or none."""

    mode: Literal["new", "existing", "none"] = "none"
    name: str | None = None
    type: Literal["none", "fixed", "basic", "service_token", "token_file"] = "none"
    settings: dict = Field(default_factory=dict)
    secrets: dict[str, str] | None = None


def _full_address(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value.startswith(("http://", "https://")) or not host_of(value):
        raise ValueError("enter a full address such as https://tickets.example.com/mcp")
    normalise_url(value)  # refuses a user name or password in the address
    return value


class ServerIn(BaseModel):
    """A new server."""

    name: str
    url: str
    title: str = ""
    description: str = ""
    owner: str = ""
    sign_in: SignInChoice = Field(default_factory=SignInChoice)
    host_kind: Literal["internal", "public"] = "internal"
    allow_http: bool = False
    timeout_s: float = Field(default=30, ge=1, le=600)
    hide_errors: bool = False
    on_change: Literal["review", "accept"] = "review"

    _name = field_validator("name")(classmethod(lambda cls, v: check_name("Server", v)))
    _url = field_validator("url")(classmethod(lambda cls, v: _full_address(v)))


class ServerPatch(BaseModel):
    """Changes to a server. Only the fields that are sent change."""

    title: str | None = None
    description: str | None = None
    owner: str | None = None
    url: str | None = None
    state: Literal["draft", "on", "off"] | None = None
    timeout_s: float | None = Field(default=None, ge=1, le=600)
    max_in_flight: int | None = Field(default=None, ge=1, le=10_000)
    hide_errors: bool | None = None
    on_change: Literal["review", "accept"] | None = None
    secrets: dict[str, str] | None = Field(
        default=None, description="Needed when the address changes"
    )
    allow_http: bool | None = Field(
        default=None, description="Accept plain HTTP for the new address's host"
    )
    sign_in: str | None = Field(
        default=None,
        description="Name of an existing sign-in to use instead; null for none. "
        "A sign-in that sends its secret as it is needs `secrets` too.",
    )

    _url = field_validator("url")(classmethod(lambda cls, v: _full_address(v)))


class StepOut(BaseModel):
    """One line of a test result."""

    ok: bool
    text: str
    hint: str | None = None


class TestOut(BaseModel):
    """The result of Test: each step, and the tools found."""

    ok: bool
    steps: list[StepOut]
    tools: list[str]
    warnings: list[str] = []


def _summary(s: Server, copy: ServerCopy | None, sign_in: SignIn | None, counts: dict) -> dict:
    return {
        "name": s.name,
        "title": s.title,
        "description": s.description,
        "owner": s.owner,
        "state": s.state,
        "source": s.source,
        "url": copy.url if copy else None,
        "status": copy.status if copy else "new",
        "last_check_at": copy.last_check_at if copy else None,
        "last_ok_at": copy.last_ok_at if copy else None,
        "last_error": copy.last_error if copy else None,
        "protocol": copy.protocol if copy else None,
        "server_version": copy.server_version if copy else None,
        "sign_in": {"name": sign_in.name, "type": sign_in.type} if sign_in else None,
        "timeout_s": s.timeout_s,
        "max_in_flight": s.max_in_flight,
        "hide_errors": s.hide_errors,
        "on_change": s.on_change,
        "tools_approved": counts.get((s.id, "approved"), 0),
        "tools_pending": counts.get((s.id, "pending"), 0),
    }


async def _get(session, name: str) -> Server:
    server = await session.scalar(select(Server).where(Server.name == name))
    if server is None:
        raise HTTPException(404, f"No server is called {name}.")
    return server


async def _copy(session, server: Server) -> ServerCopy | None:
    return await session.scalar(select(ServerCopy).where(ServerCopy.server_id == server.id))


def _needs_confirmation(row: SignIn) -> bool:
    """A fetched token that sends no secret as it is: a new address needs the admin's OK.

    Why: ADR section 8. Moving the address and confirming it are two steps, so
    one request can't send live tokens to another host. A sign-in that also
    sends a secret as it is gets the secret entered again instead, which
    confirms the address too.
    """
    if row.type not in TOKEN_TYPES:
        return False
    settings = parse_settings({**row.settings, "type": row.type})
    return not any(h.secret for h in settings.extra_headers)


def _problem(state, server: Server, copy: ServerCopy | None, row: SignIn | None) -> str | None:
    """Why the sign-in may not be used at this address, straight from the database.

    The snapshot only holds servers that are on, so a draft or a switched-off
    server would otherwise never show "confirm the new address".
    """
    if row is None or copy is None:
        return None
    try:
        return binding_problem(sign_in_snap(row, state.vault), server.name, copy.url)
    except Exception:
        # Unreadable settings or secrets are reported on the sign-in page instead.
        return None


async def _allow_host(session, url: str, kind: str, allow_http: bool, local: bool) -> None:
    host = host_of(url)
    row = await session.get(AllowedHost, host)
    if row is None:
        session.add(
            AllowedHost(
                host=host,
                kind=kind,
                sources=["ui"],
                allow_http=allow_http or (local and host in LOCAL_HOST_NAMES),
            )
        )
    elif allow_http and not row.allow_http:
        row.allow_http = True


@router.get("")
async def list_servers(session: Session, _: Viewer) -> list[dict]:
    """Every server with its status and tool counts."""
    servers = (await session.scalars(select(Server).order_by(Server.name))).all()
    copies = {c.server_id: c for c in (await session.scalars(select(ServerCopy))).all()}
    sign_ins = {s.id: s for s in (await session.scalars(select(SignIn))).all()}
    counts = {
        (sid, st): n
        for sid, st, n in (
            await session.execute(
                select(ToolDefinition.server_id, ToolDefinition.state, func.count()).group_by(
                    ToolDefinition.server_id, ToolDefinition.state
                )
            )
        ).all()
    }
    return [_summary(s, copies.get(s.id), sign_ins.get(s.sign_in_id), counts) for s in servers]


@router.post("", status_code=201)
async def add_server(body: ServerIn, session: Session, state: State, user: Editor) -> dict:
    """Save a new server as a draft, with its sign-in and allowed hosts."""
    if await session.scalar(select(Server).where(Server.name == body.name)):
        raise HTTPException(409, f"A server called {body.name} already exists.")
    local = state.settings.local_setup
    warnings = []
    if host_of(body.url) in ("localhost", "127.0.0.1") and local:
        warnings.append(
            "Inside a container, localhost means the container itself. Did you "
            "mean host.containers.internal?"
        )
    server = Server(
        name=body.name,
        title=body.title or body.name,
        description=body.description,
        owner=body.owner,
        timeout_s=body.timeout_s,
        hide_errors=body.hide_errors,
        on_change=body.on_change,
        state="draft",
    )
    session.add(server)
    await session.flush()
    session.add(ServerCopy(server_id=server.id, url=body.url))
    await session.flush()
    await _allow_host(session, body.url, body.host_kind, body.allow_http, local)
    choice = body.sign_in
    try:
        if choice.mode == "new":
            default = f"{body.name}-sign-in" if len(body.name) <= 32 else body.name
            try:
                sign_in_name = check_name("Sign-in", choice.name or default)
            except ValueError as error:
                raise HTTPException(400, str(error)) from None
            if await session.scalar(select(SignIn).where(SignIn.name == sign_in_name)):
                raise HTTPException(409, f"A sign-in called {sign_in_name} already exists.")
            row = await store.save(
                session,
                state.vault,
                row=None,
                name=sign_in_name,
                kind=choice.type,
                settings_in=choice.settings,
                secrets=choice.secrets,
                used_by=[body.name],
            )
            server.sign_in_id = row.id
            if choice.type == "service_token":
                await _allow_host(
                    session, str(row.settings["token_url"]), body.host_kind, body.allow_http, local
                )
        elif choice.mode == "existing":
            row = await session.scalar(select(SignIn).where(SignIn.name == choice.name))
            if row is None:
                raise HTTPException(404, f"No sign-in is called {choice.name}.")
            if problem := managed.edit_problem("sign-in", row):
                raise HTTPException(409, problem)
            await store.bind_server(session, state.vault, row, body.name, body.url, choice.secrets)
            await store.drop_token(session, row)
            server.sign_in_id = row.id
    except store.SignInProblem as problem:
        raise HTTPException(400, str(problem)) from None
    await record(
        session,
        actor=user.name,
        action="create",
        kind="server",
        name=body.name,
        after={"url": body.url, "sign_in": choice.mode},
    )
    await session.commit()
    return {"name": body.name, "warnings": warnings}


@router.get("/{name}")
async def server_detail(name: str, session: Session, state: State, _: Viewer) -> dict:
    """Copies, tools, sign-in state with time to expiry, and the apps that use it."""
    server = await _get(session, name)
    copy = await _copy(session, server)
    sign_in = await session.get(SignIn, server.sign_in_id) if server.sign_in_id else None
    defs = (
        await session.scalars(
            select(ToolDefinition)
            .where(ToolDefinition.server_id == server.id)
            .order_by(ToolDefinition.original_name)
        )
    ).all()
    offered = set()
    if copy:
        offered = set(
            (
                await session.scalars(
                    select(CopyTool.definition_id).where(CopyTool.copy_id == copy.id)
                )
            ).all()
        )
    apps = (
        await session.execute(
            select(App.name, Rule.tools)
            .join(Rule, Rule.app_id == App.id)
            .where(Rule.server_id == server.id)
        )
    ).all()
    token = await session.get(SignInToken, sign_in.id) if sign_in else None
    snapshot = state.holder.current
    snap = snapshot.servers.get(name) if snapshot else None
    counts = {(server.id, d.state): sum(1 for x in defs if x.state == d.state) for d in defs}
    return {
        **_summary(server, copy, sign_in, counts),
        "problem": (snap.problem if snap else None) or _problem(state, server, copy, sign_in),
        "tools": [
            {
                "id": str(d.id),
                "name": d.original_name,
                "exposed_name": d.exposed_name,
                "state": d.state,
                "offered": d.id in offered,
                "description": d.definition.get("description", ""),
                "may_change_data": approvals.may_change_data(d.definition),
                "destructive": approvals.is_destructive(d.definition),
                "decided_by": d.decided_by,
                "decided_at": d.decided_at,
            }
            for d in defs
        ],
        "apps": [{"name": a, "tools": t or "all-approved"} for a, t in apps],
        "token": {
            "expires_at": token.expires_at,
            "failures": token.failures,
            "last_error": token.last_error,
            "next_attempt_at": token.next_attempt_at,
        }
        if token
        else None,
    }


@router.patch("/{name}")
async def change_server(
    name: str, body: ServerPatch, session: Session, state: State, user: Editor
) -> dict:
    """Change a server. A new address must be confirmed or needs the secret again.

    ``on_change: accept`` was chosen for one address and sign-in: changing either
    switches it back to ``review`` (outside the local setup), unless the same
    request chooses ``accept`` again.
    """
    server = await _get(session, name)
    before = {"state": server.state, "title": server.title}
    old_sign_in, moved = server.sign_in_id, None
    # An admin may switch a file's server off, or choose how its tool changes are handled.
    if body.model_dump(exclude_unset=True).keys() - {"state", "on_change"} and (
        problem := managed.edit_problem("server", server)
    ):
        raise HTTPException(409, problem)
    if problem := managed.switch_problem("server", server, body.state):
        raise HTTPException(409, problem)
    for field in (
        "title",
        "description",
        "owner",
        "timeout_s",
        "max_in_flight",
        "hide_errors",
        "on_change",
        "state",
    ):
        value = getattr(body, field)
        if value is not None:
            setattr(server, field, value)
    if body.url and body.url != (copy := await _copy(session, server)).url:
        moved = "address"
        # A new host gets the kind of the old one: a server on a public host stays
        # under the public-address check. New entries default to internal, which
        # is what the local setup and most company servers are.
        old_host = await session.get(AllowedHost, host_of(copy.url))
        kind = old_host.kind if old_host else "internal"
        copy.url = body.url.strip()
        copy.status, copy.failures, copy.tools_read_at = "new", 0, None
        copy.next_check_at = datetime.now(UTC)
        await _allow_host(
            session, copy.url, kind, bool(body.allow_http), state.settings.local_setup
        )
        row = await session.get(SignIn, server.sign_in_id) if server.sign_in_id else None
        if row is not None and not _needs_confirmation(row):
            try:
                await store.bind_server(
                    session, state.vault, row, server.name, copy.url, body.secrets
                )
            except store.SignInProblem as problem:
                raise HTTPException(400, str(problem)) from None
    if "sign_in" in body.model_fields_set:
        await _change_sign_in(session, state, server, body.sign_in, body.secrets)
        moved = moved or ("sign-in" if server.sign_in_id != old_sign_in else None)
    after = body.model_dump(exclude_unset=True, exclude={"secrets"})
    # Accept was chosen for the old address or sign-in. Only choosing it again keeps it.
    kept = body.on_change == "accept" or state.settings.local_setup
    if moved and server.on_change == "accept" and not kept:
        server.on_change = after["on_change"] = "review"
        after["why"] = f"auto-accept switched off: {moved} changed by {user.name}"
    server.updated_at = datetime.now(UTC)
    await record(
        session,
        actor=user.name,
        action="update",
        kind="server",
        name=name,
        before=before,
        after=after,
    )
    await session.commit()
    return {"ok": True}


async def _change_sign_in(
    session, state, server: Server, name: str | None, secrets: dict[str, str] | None
) -> None:
    """Move a server to another sign-in (or none). The old one forgets this server."""
    new = None
    if name is not None:
        new = await session.scalar(select(SignIn).where(SignIn.name == name))
        if new is None:
            raise HTTPException(404, f"No sign-in is called {name}.")
        if new.source != server.source and (problem := managed.edit_problem("sign-in", new)):
            raise HTTPException(409, problem)
    if new is not None and new.id == server.sign_in_id:
        return
    copy = await _copy(session, server)
    if new is not None:
        try:
            await store.bind_server(session, state.vault, new, server.name, copy.url, secrets)
        except store.SignInProblem as problem:
            raise HTTPException(400, str(problem)) from None
    if server.sign_in_id and (old := await session.get(SignIn, server.sign_in_id)):
        store.unbind_server(state.vault, old, server.name)
    server.sign_in_id = new.id if new else None
    copy.status, copy.failures = "new", 0
    copy.next_check_at = datetime.now(UTC)


@router.post("/{name}/test")
async def test_server(name: str, session: Session, state: State, _: Editor) -> TestOut:
    """Check the server now, step by step, and store the result like a regular check.

    A sign-in that may not be used at this address is reported without
    contacting the server, so Test never sends a token to an unconfirmed address.
    """
    server = await _get(session, name)
    copy = await _copy(session, server)
    if copy is None:
        raise HTTPException(409, "This server has no address yet.")
    row = await session.get(SignIn, server.sign_in_id) if server.sign_in_id else None
    if problem := _problem(state, server, copy, row):
        hint = (
            "Press Confirm address on the server page."
            if "confirm" in problem
            else "Use Edit and enter the secret with the address, or edit the sign-in."
        )
        return TestOut(ok=False, steps=[StepOut(ok=False, text=problem, hint=hint)], tools=[])
    copy.next_check_at = datetime.now(UTC)
    await session.commit()
    result = await state.checker.check(copy.id, read_tools=True)
    sign_in = await session.get(SignIn, server.sign_in_id) if server.sign_in_id else None
    warnings = []
    if sign_in is None or sign_in.type == "none":
        warnings.append("No sign-in: anyone who can reach this address can call it.")
    if sign_in and len(sign_in.used_by or []) > 1:
        warnings.append(
            "This sign-in opens several servers. Each of them could use the token "
            "against the others."
        )
    return TestOut(
        ok=result.ok,
        steps=[StepOut(**vars(s)) for s in result.steps],
        tools=[t.name for t in result.tools],
        warnings=warnings,
    )


@router.post("/{name}/confirm-address")
async def confirm_address(name: str, session: Session, state: State, user: Editor) -> dict:
    """Let a fetched-token sign-in send its token to this server's new address."""
    server = await _get(session, name)
    copy = await _copy(session, server)
    row = await session.get(SignIn, server.sign_in_id) if server.sign_in_id else None
    if row is None:
        raise HTTPException(409, "This server has no sign-in.")
    try:
        await store.bind_server(session, state.vault, row, server.name, copy.url, None)
    except store.SignInProblem as problem:
        raise HTTPException(400, str(problem)) from None
    await record(
        session,
        actor=user.name,
        action="confirm-address",
        kind="server",
        name=name,
        after={"url": copy.url},
    )
    await session.commit()
    return {"ok": True}


@router.delete("/{name}")
async def delete_server(name: str, session: Session, state: State, user: Editor) -> dict:
    """Delete a server with its rules and approvals. A new one with this name starts fresh."""
    server = await _get(session, name)
    if problem := managed.delete_problem("server", server):
        raise HTTPException(409, problem)
    if server.sign_in_id and (row := await session.get(SignIn, server.sign_in_id)):
        store.unbind_server(state.vault, row, server.name)
    await session.delete(server)
    await record(session, actor=user.name, action="delete", kind="server", name=name)
    await session.commit()
    return {"ok": True}
