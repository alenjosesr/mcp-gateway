"""Apps: what each app can use (rules), its keys, limits, and how to connect it."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, literal_column, select
from sqlalchemy.exc import IntegrityError

from mcpgw import budget, identity
from mcpgw.api import try_run
from mcpgw.api.deps import Editor, Session, State, Viewer
from mcpgw.db.models import (
    GROUPS_FORMAT,
    ApiKey,
    App,
    AppClient,
    CallLog,
    CallStats,
    Rule,
    Server,
)
from mcpgw.names import check_name
from mcpgw.registry import managed
from mcpgw.registry.changes import record

router = APIRouter(prefix="/api/apps", tags=["apps"])
#: Separate prefix: an app may well be called "unknown-clients".
unknown_router = APIRouter(prefix="/api/unknown-clients", tags=["apps"])
MAX_KEYS = 2
MAX_GROUPS = 50


def _no_store(response: Response) -> None:
    """A new key is shown once: no browser or proxy may keep a copy of the answer."""
    response.headers["Cache-Control"] = "no-store"


class RuleIn(BaseModel):
    """App may use ``tools`` (original names) on ``server``, or ``all-approved``.

    ``groups``: only for people in one of these groups, by the ID the company
    login sends. Such a rule never matches an app key or a token without a person.
    """

    server: str
    tools: list[str] | Literal["all-approved"] = "all-approved"
    groups: list[str] | None = None

    @field_validator("groups")
    @classmethod
    def _groups(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        groups = sorted({g.strip() for g in value if g.strip()})
        if not groups:
            # An empty list must not quietly become "everyone".
            raise ValueError("name at least one group, or leave groups out for everyone")
        if len(groups) > MAX_GROUPS:
            raise ValueError(f"a rule can name at most {MAX_GROUPS} groups")
        if any(len(g) > 200 for g in groups):
            raise ValueError("a group ID can have at most 200 characters")
        return groups


class ClientIn(BaseModel):
    """A client ID of the company login (``MCPGW_OIDC_ISSUER``) that belongs to this app."""

    client_id: str = Field(min_length=1, max_length=200)

    @field_validator("client_id")
    @classmethod
    def _strip(cls, value: str) -> str:
        if value != value.strip() or any(ord(ch) < 32 for ch in value):
            raise ValueError("a client ID has no spaces around it and no control characters")
        return value


class AppIn(BaseModel):
    """A new app, its rules and the lifetime of its first key."""

    name: str
    title: str = ""
    owner: str = ""
    calls_per_minute: int = Field(default=600, ge=1, le=100_000)
    rules: list[RuleIn] = Field(default_factory=list)
    key_days: int = Field(default=90, ge=1, le=366)

    _name = field_validator("name")(classmethod(lambda cls, v: check_name("App", v)))


class AppPatch(BaseModel):
    """Changes to an app."""

    title: str | None = None
    owner: str | None = None
    state: Literal["on", "off"] | None = None
    calls_per_minute: int | None = Field(default=None, ge=1, le=100_000)


class KeyIn(BaseModel):
    """A new key's lifetime and a name to recognise it by."""

    days: int = Field(default=90, ge=1, le=366)
    name: str = Field(default="", max_length=100)


#: The environment variable the project ``.mcp.json`` reads the key from.
KEY_VARIABLE = "MCPGW_KEY"


def connect_snippets(public_url: str, key: str, server: str | None = None) -> dict[str, str]:
    """Ready-to-copy settings for common MCP clients.

    Without ``server``: every server the app may use, at ``/mcp``. With it: one
    server's address, ``/mcp/{server}``, named after the server in the client,
    so Claude Code shows ``mcp__tickets__get_ticket``.

    ``claude_code_project`` is a ``.mcp.json`` for a project folder. Such files
    are usually committed, so it never holds the key: Claude Code fills in
    ``${MCPGW_KEY}`` from the environment.
    """
    url = f"{public_url}/mcp/{server}" if server else f"{public_url}/mcp"
    name = server or "gateway"
    return {
        "claude_code": f"claude mcp add --transport http {name} {url} "
        f'--header "Authorization: Bearer {key}"',
        "claude_code_project": json.dumps(
            {
                "mcpServers": {
                    name: {
                        "type": "http",
                        "url": url,
                        "headers": {"Authorization": f"Bearer ${{{KEY_VARIABLE}}}"},
                    }
                }
            },
            indent=2,
        ),
        "cursor": (
            '{\n  "mcpServers": {\n    "' + name + '": {\n      "url": "' + url + '",\n'
            '      "headers": { "Authorization": "Bearer ' + key + '" }\n    }\n  }\n}'
        ),
        "vscode": (
            '{\n  "servers": {\n    "'
            + name
            + '": {\n      "type": "http",\n      "url": "'
            + url
            + '",\n      "headers": { "Authorization": "Bearer '
            + key
            + '" }\n    }\n  }\n}'
        ),
        "python": (
            "from fastmcp import Client\n\n"
            f'async with Client("{url}", auth="{key}") as client:\n'
            "    tools = await client.list_tools()\n"
        ),
    }


def connect_by_server(public_url: str, key: str, servers: Iterable[str]) -> dict[str, dict]:
    """The same settings for each server the app has a rule for, at its own address."""
    return {s: connect_snippets(public_url, key, s) for s in sorted(set(servers))}


async def _get(session, name: str) -> App:
    app = await session.scalar(select(App).where(App.name == name))
    if app is None:
        raise HTTPException(404, f"No app is called {name}.")
    return app


async def _replace_rules(session, app: App, rules: list[RuleIn]) -> None:
    """An app's rules are always replaced as a whole."""
    servers = {s.name: s for s in (await session.scalars(select(Server))).all()}
    for old in (await session.scalars(select(Rule).where(Rule.app_id == app.id))).all():
        await session.delete(old)
    for r in rules:
        server = servers.get(r.server)
        if server is None:
            raise HTTPException(400, f"No server is called {r.server}.")
        session.add(
            Rule(
                app_id=app.id,
                server_id=server.id,
                tools=None if r.tools == "all-approved" else sorted(set(r.tools)),
                groups=r.groups,
                # Older copies would ignore the groups and give the tool to
                # everyone, so they must leave this rule out (ADR section 17).
                min_format=GROUPS_FORMAT if r.groups else 1,
            )
        )


async def _rules_out(session, app: App) -> list[dict]:
    rows = (
        await session.execute(
            select(Server.name, Rule.tools, Rule.groups)
            .join(Server, Server.id == Rule.server_id)
            .where(Rule.app_id == app.id)
        )
    ).all()
    # ``groups`` only on rules that have them, so a rule for everyone reads as before.
    return [
        {
            "server": s,
            "tools": t if t is not None else "all-approved",
            **({"groups": g} if g else {}),
        }
        for s, t, g in rows
    ]


async def _clients_out(session, app: App) -> list[dict]:
    rows = (
        await session.scalars(
            select(AppClient).where(AppClient.app_id == app.id).order_by(AppClient.client_id)
        )
    ).all()
    return [
        {
            "id": str(c.id),
            "issuer": c.issuer,
            "client_id": c.client_id,
            "last_seen_at": c.last_seen_at,
        }
        for c in rows
    ]


@router.get("")
async def list_apps(session: Session, state: State, _: Viewer) -> list[dict]:
    """Every app with its rules, when it last connected, and its context budget."""
    apps = (await session.scalars(select(App).order_by(App.name))).all()
    rules = await budget.stored_rules(session)
    snapshot = state.holder.current
    used = dict(
        (
            await session.execute(
                select(ApiKey.app_id, func.max(ApiKey.last_used_at)).group_by(ApiKey.app_id)
            )
        ).all()
    )
    seen = (
        await session.execute(
            select(AppClient.app_id, func.max(AppClient.last_seen_at))
            .where(AppClient.app_id.is_not(None))
            .group_by(AppClient.app_id)
        )
    ).all()
    for app_id, last in seen:  # a company token counts as connecting too
        if last and (used.get(app_id) is None or last > used[app_id]):
            used[app_id] = last
    return [
        {
            "name": a.name,
            "title": a.title,
            "owner": a.owner,
            "state": a.state,
            "calls_per_minute": a.calls_per_minute,
            "source": a.source,
            "last_used_at": used.get(a.id),
            "rules": await _rules_out(session, a),
            "budget": budget.summary(snapshot, budget.app_snap(a.id, a.name, rules.get(a.id, ()))),
        }
        for a in apps
    ]


@router.post("", status_code=201)
async def add_app(
    body: AppIn, response: Response, session: Session, state: State, user: Editor
) -> dict:
    """Create an app with its rules. The key is shown once, with ready-to-copy settings."""
    if await session.scalar(select(App).where(App.name == body.name)):
        raise HTTPException(409, f"An app called {body.name} already exists.")
    app = App(
        name=body.name,
        title=body.title or body.name,
        owner=body.owner,
        calls_per_minute=body.calls_per_minute,
    )
    session.add(app)
    await session.flush()
    await _replace_rules(session, app, body.rules)
    row, key = await identity.create_app_key(session, app.id, name="first key", days=body.key_days)
    await record(
        session,
        actor=user.name,
        action="create",
        kind="app",
        name=app.name,
        after={"rules": [r.model_dump(exclude_none=True) for r in body.rules]},
    )
    await session.commit()
    _no_store(response)
    return {
        "name": app.name,
        "key": key,
        "key_prefix": row.prefix,
        "expires_at": row.expires_at,
        "connect": connect_snippets(state.settings.public_url, key),
        "connect_servers": connect_by_server(
            state.settings.public_url, key, (r.server for r in body.rules)
        ),
    }


@router.get("/{name}")
async def app_detail(name: str, session: Session, state: State, _: Viewer) -> dict:
    """Rules, keys (never the key itself), limits and whether it has connected."""
    app = await _get(session, name)
    keys = (
        await session.scalars(
            select(ApiKey).where(ApiKey.app_id == app.id).order_by(ApiKey.created_at)
        )
    ).all()
    now = datetime.now(UTC)
    rules = await _rules_out(session, app)
    clients = await _clients_out(session, app)
    return {
        "name": app.name,
        "title": app.title,
        "owner": app.owner,
        "state": app.state,
        "calls_per_minute": app.calls_per_minute,
        "source": app.source,
        "rules": rules,
        "keys": [
            {
                "id": str(k.id),
                "name": k.name,
                "prefix": k.prefix,
                "expires_at": k.expires_at,
                "last_used_at": k.last_used_at,
                "expires_soon": (k.expires_at - now).days < 14,
            }
            for k in keys
        ],
        "clients": clients,
        "oidc_issuer": state.settings.oidc_issuer,
        "connected": any(k.last_used_at for k in keys) or any(c["last_seen_at"] for c in clients),
        "connect": connect_snippets(state.settings.public_url, "<your key>"),
        "connect_servers": connect_by_server(
            state.settings.public_url, "<your key>", (r["server"] for r in rules)
        ),
    }


def _stats_calls(app: str, since: datetime):
    """Calls per tool from the per-minute counts: a few rows per tool and minute."""
    return (
        select(
            CallStats.server, CallStats.tool, func.sum(CallStats.count), func.max(CallStats.minute)
        )
        .where(CallStats.app == app, CallStats.minute >= since)
        .group_by(CallStats.server, CallStats.tool)
    )


def _try_it_runs(app: str, since: datetime):
    """An admin's Try it runs per tool, read with the partial index ``ix_call_log_try_it``.

    The WHERE clause must keep ``via = 'try_it'`` as a literal so Postgres can
    match it to the index's predicate.
    """
    return (
        select(CallLog.server, CallLog.tool, func.count())
        .where(CallLog.via == literal_column(f"'{try_run.VIA}'"), CallLog.app == app)
        .where(CallLog.ts >= since)
        .group_by(CallLog.server, CallLog.tool)
    )


async def _own_calls(
    session, app: str, since: datetime
) -> dict[tuple[str, str], tuple[int, datetime | None]]:
    """The app's own calls per (server, tool) since ``since``, and the last one's minute.

    An admin's Try it run (``via = 'try_it'``) says nothing about whether the
    app's model uses a tool, but the per-minute counts include it. Counting
    the app's rows in the call log instead would read every call of a busy
    app on each page load, so this sums the per-minute counts and subtracts
    the Try it runs, which are few and found through a partial index.

    Two edges, both on the side of "used", which is the safe side for a hint
    that suggests removing tools:

    - The subtraction needs the Try it rows still in the call log. Today both
      tables are pruned together to ``MCPGW_LOG_DAYS`` and the window is never
      longer, but if the call log ever keeps fewer days than the counts (a
      partition dropped by hand, or a longer stats retention later), older
      Try it runs can't be subtracted and a tool only an admin tried shows
      as used. It is never wrongly shown as unused.
    - ``last`` is the last minute with any call, so it can be the minute of a
      Try it run that came after the app's own last call.
    """
    tried = {
        (server, tool): int(n)
        for server, tool, n in (await session.execute(_try_it_runs(app, since))).all()
    }
    usage = {}
    for server, tool, calls, last in (await session.execute(_stats_calls(app, since))).all():
        own = int(calls) - tried.get((server, tool), 0)
        if own > 0:
            usage[(server, tool)] = (own, last)
    return usage


@router.get("/{name}/budget")
async def app_budget(name: str, session: Session, state: State, _: Viewer) -> dict:
    """How much of a model's context this app's tool list takes, and which tools go unused.

    The tools are exactly what ``tools/list`` on ``/mcp`` gives the app (for
    a person in every group its rules name, so the longest list); the
    tokens are an estimate (``mcpgw.budget``). Calls come from the per-minute
    counts, which are kept for ``MCPGW_LOG_DAYS``, so the window is the shorter
    of that and 30 days. "Unused" is only claimed when the app is older than
    the window; otherwise ``unused_known`` is false and the UI says so.
    """
    # Only the app's own calls count, not Try it runs (see _own_calls). Kept out
    # of the docstring, which is also the API description in ui/src/api/schema.d.ts.
    app = await _get(session, name)
    rules = (await budget.stored_rules(session, app.id)).get(app.id, ())
    snap = budget.app_snap(app.id, app.name, rules)
    snapshot = state.holder.current
    now = datetime.now(UTC)
    days = min(budget.WINDOW_DAYS, state.settings.log_days)
    since = now - timedelta(days=days)
    usage = await _own_calls(session, app.name, since)
    tools = budget.served(snapshot, snap) if snapshot else []
    tokens = budget.tool_tokens(snapshot) if snapshot else {}
    unused_known = app.created_at <= since
    listed = []
    by_server: dict[str, dict] = {}
    for t in tools:
        calls, last = usage.get((t.server, t.original_name), (0, None))
        n = tokens.get(t.exposed_name, 0)
        listed.append(
            {
                "name": t.exposed_name,
                "server": t.server,
                "tool": t.original_name,
                "tokens": n,
                "calls": calls,
                "last_called_at": last,
                "unused": calls == 0,
            }
        )
        entry = by_server.setdefault(
            t.server,
            {"server": t.server, "tools": 0, "tokens": 0, "covers": []},
        )
        entry["tools"] += 1
        entry["tokens"] += n
    if snapshot:
        for entry in by_server.values():
            entry["covers"] = budget.covers(snapshot, snapshot.servers[entry["server"]].id)
    total = sum(t["tokens"] for t in listed)
    return {
        "app": app.name,
        "state": app.state,
        "tool_count": len(listed),
        "tokens": total,
        "level": budget.level(len(listed), total),
        "estimate": budget.ESTIMATE_NOTE,
        "chars_per_token": budget.CHARS_PER_TOKEN,
        "thresholds": {
            "warn": {"tools": budget.WARN_TOOLS, "tokens": budget.WARN_TOKENS},
            "high": {"tools": budget.HIGH_TOOLS, "tokens": budget.HIGH_TOKENS},
        },
        "window": {
            "days": days,
            "wanted_days": budget.WINDOW_DAYS,
            "since": since,
            "app_created_at": app.created_at,
        },
        "unused_known": unused_known,
        "servers": sorted(by_server.values(), key=lambda s: -s["tokens"]),
        "rules": await _rules_out(session, app),
        "tools": sorted(listed, key=lambda t: (-t["tokens"], t["name"])),
    }


@router.patch("/{name}")
async def change_app(name: str, body: AppPatch, session: Session, user: Editor) -> dict:
    """Change an app, or switch it off."""
    app = await _get(session, name)
    changes = body.model_dump(exclude_unset=True)
    if changes.keys() - {"state"} and (problem := managed.edit_problem("app", app)):
        raise HTTPException(409, problem)
    if problem := managed.switch_problem("app", app, body.state):
        raise HTTPException(409, problem)
    for field, value in changes.items():
        setattr(app, field, value)
    await record(session, actor=user.name, action="update", kind="app", name=name, after=changes)
    await session.commit()
    return {"ok": True}


@router.put("/{name}/rules")
async def set_rules(name: str, rules: list[RuleIn], session: Session, user: Editor) -> dict:
    """Replace all rules of an app."""
    app = await _get(session, name)
    if problem := managed.edit_problem("app", app):
        raise HTTPException(409, problem)
    await _replace_rules(session, app, rules)
    await record(
        session,
        actor=user.name,
        action="set-rules",
        kind="app",
        name=name,
        after={"rules": [r.model_dump(exclude_none=True) for r in rules]},
    )
    await session.commit()
    return {"ok": True}


@router.post("/{name}/keys", status_code=201)
async def add_key(
    name: str, body: KeyIn, response: Response, session: Session, state: State, user: Editor
) -> dict:
    """A second key, so keys can be changed without a gap. At most two per app."""
    app = await _get(session, name)
    count = await session.scalar(
        select(func.count()).select_from(ApiKey).where(ApiKey.app_id == app.id)
    )
    if count >= MAX_KEYS:
        raise HTTPException(409, "An app can have two keys. Delete the old one first.")
    row, key = await identity.create_app_key(
        session, app.id, name=body.name or "new key", days=body.days
    )
    await record(
        session,
        actor=user.name,
        action="add-key",
        kind="app",
        name=name,
        after={"prefix": row.prefix},
    )
    servers = [r["server"] for r in await _rules_out(session, app)]
    await session.commit()
    _no_store(response)
    return {
        "key": key,
        "key_prefix": row.prefix,
        "expires_at": row.expires_at,
        "connect": connect_snippets(state.settings.public_url, key),
        "connect_servers": connect_by_server(state.settings.public_url, key, servers),
    }


@router.delete("/{name}/keys/{key_id}")
async def delete_key(name: str, key_id: str, session: Session, user: Editor) -> dict:
    """Delete a key. Apps using it get 401 within seconds."""
    app = await _get(session, name)
    row = await session.get(ApiKey, key_id)
    if row is None or row.app_id != app.id:
        raise HTTPException(404, "No such key.")
    await session.delete(row)
    await record(
        session,
        actor=user.name,
        action="delete-key",
        kind="app",
        name=name,
        after={"prefix": row.prefix},
    )
    await session.commit()
    return {"ok": True}


@router.delete("/{name}")
async def delete_app(name: str, session: Session, user: Editor) -> dict:
    """Delete an app, its rules and keys."""
    app = await _get(session, name)
    if problem := managed.delete_problem("app", app):
        raise HTTPException(409, problem)
    await session.delete(app)
    await record(session, actor=user.name, action="delete", kind="app", name=name)
    await session.commit()
    return {"ok": True}


@router.post("/{name}/clients", status_code=201)
async def add_client(
    name: str, body: ClientIn, session: Session, state: State, user: Editor
) -> dict:
    """Let this app call ``/mcp`` with company tokens issued to this client ID.

    A client that was refused before (listed under unknown apps) is taken over.
    """
    issuer = state.settings.oidc_issuer
    if not issuer:
        raise HTTPException(400, "Set MCPGW_OIDC_ISSUER first: there is no company login.")
    app = await _get(session, name)
    row = await session.scalar(
        select(AppClient).where(AppClient.issuer == issuer, AppClient.client_id == body.client_id)
    )
    if row is not None and row.app_id is not None:
        owner = await session.get(App, row.app_id)
        raise HTTPException(
            409, f"The client ID {body.client_id} already belongs to the app {owner.name}."
        )
    if row is None:
        row = AppClient(issuer=issuer, client_id=body.client_id)
        session.add(row)
    row.app_id = app.id
    await record(
        session,
        actor=user.name,
        action="add-client",
        kind="app",
        name=name,
        after={"issuer": issuer, "client_id": body.client_id},
    )
    try:
        await session.commit()
    except IntegrityError:
        raise HTTPException(409, f"The client ID {body.client_id} was just added.") from None
    return {"id": str(row.id), "issuer": issuer, "client_id": body.client_id}


@router.delete("/{name}/clients/{client_row}")
async def delete_client(name: str, client_row: str, session: Session, user: Editor) -> dict:
    """Stop accepting this client ID's company tokens for the app. Takes seconds."""
    app = await _get(session, name)
    try:
        row = await session.get(AppClient, uuid.UUID(client_row))
    except ValueError:
        row = None
    if row is None or row.app_id != app.id:
        raise HTTPException(404, "No such client ID.")
    await session.delete(row)
    await record(
        session,
        actor=user.name,
        action="delete-client",
        kind="app",
        name=name,
        after={"issuer": row.issuer, "client_id": row.client_id},
    )
    await session.commit()
    return {"ok": True}


@unknown_router.get("")
async def unknown_clients(session: Session, state: State, _: Viewer) -> list[dict]:
    """Client IDs whose valid company tokens were refused because no app has them.

    Only the current company login's, newest first. Gateway copies keep at
    most ``calllog.MAX_UNKNOWN_CLIENTS``.
    """
    issuer = state.settings.oidc_issuer
    if not issuer:
        return []
    rows = (
        await session.scalars(
            select(AppClient)
            .where(AppClient.app_id.is_(None), AppClient.issuer == issuer)
            .order_by(AppClient.last_seen_at.desc().nulls_last())
        )
    ).all()
    return [
        {
            "id": str(c.id),
            "issuer": c.issuer,
            "client_id": c.client_id,
            "first_seen_at": c.created_at,
            "last_seen_at": c.last_seen_at,
        }
        for c in rows
    ]
