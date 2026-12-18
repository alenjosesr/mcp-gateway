"""Apps: what each app can use (rules), its keys, limits, and how to connect it."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from mcpgw import budget, identity
from mcpgw.api.deps import Admin, Session, State
from mcpgw.db.models import ApiKey, App, CallStats, Rule, Server
from mcpgw.names import check_name
from mcpgw.registry import managed
from mcpgw.registry.changes import record

router = APIRouter(prefix="/api/apps", tags=["apps"])
MAX_KEYS = 2


def _no_store(response: Response) -> None:
    """A new key is shown once: no browser or proxy may keep a copy of the answer."""
    response.headers["Cache-Control"] = "no-store"


class RuleIn(BaseModel):
    """App may use ``tools`` (original names) on ``server``, or ``all-approved``."""

    server: str
    tools: list[str] | Literal["all-approved"] = "all-approved"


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
            )
        )


async def _rules_out(session, app: App) -> list[dict]:
    rows = (
        await session.execute(
            select(Server.name, Rule.tools)
            .join(Server, Server.id == Rule.server_id)
            .where(Rule.app_id == app.id)
        )
    ).all()
    return [{"server": s, "tools": t if t is not None else "all-approved"} for s, t in rows]


@router.get("")
async def list_apps(session: Session, state: State, _: Admin) -> list[dict]:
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
    body: AppIn, response: Response, session: Session, state: State, user: Admin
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
        actor=user,
        action="create",
        kind="app",
        name=app.name,
        after={"rules": [r.model_dump() for r in body.rules]},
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
async def app_detail(name: str, session: Session, state: State, _: Admin) -> dict:
    """Rules, keys (never the key itself), limits and whether it has connected."""
    app = await _get(session, name)
    keys = (
        await session.scalars(
            select(ApiKey).where(ApiKey.app_id == app.id).order_by(ApiKey.created_at)
        )
    ).all()
    now = datetime.now(UTC)
    rules = await _rules_out(session, app)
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
        "connected": any(k.last_used_at for k in keys),
        "connect": connect_snippets(state.settings.public_url, "<your key>"),
        "connect_servers": connect_by_server(
            state.settings.public_url, "<your key>", (r["server"] for r in rules)
        ),
    }


@router.get("/{name}/budget")
async def app_budget(name: str, session: Session, state: State, _: Admin) -> dict:
    """How much of a model's context this app's tool list takes, and which tools go unused.

    The tools are exactly what ``tools/list`` on ``/mcp`` gives the app; the
    tokens are an estimate (``mcpgw.budget``). Calls come from the per-minute
    counts, which are kept for ``MCPGW_LOG_DAYS``, so the window is the shorter
    of that and 30 days. "Unused" is only claimed when the app is older than
    the window; otherwise ``unused_known`` is false and the UI says so.
    """
    app = await _get(session, name)
    rules = (await budget.stored_rules(session, app.id)).get(app.id, ())
    snap = budget.app_snap(app.id, app.name, rules)
    snapshot = state.holder.current
    now = datetime.now(UTC)
    days = min(budget.WINDOW_DAYS, state.settings.log_days)
    since = now - timedelta(days=days)
    usage = {
        (server, tool): (int(calls), last)
        for server, tool, calls, last in (
            await session.execute(
                select(
                    CallStats.server,
                    CallStats.tool,
                    func.sum(CallStats.count),
                    func.max(CallStats.minute),
                )
                .where(CallStats.app == app.name, CallStats.minute >= since)
                .group_by(CallStats.server, CallStats.tool)
            )
        ).all()
    }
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
            entry["covers"] = budget.covers(snapshot, snap, snapshot.servers[entry["server"]].id)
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
async def change_app(name: str, body: AppPatch, session: Session, user: Admin) -> dict:
    """Change an app, or switch it off."""
    app = await _get(session, name)
    changes = body.model_dump(exclude_unset=True)
    if changes.keys() - {"state"} and (problem := managed.edit_problem("app", app)):
        raise HTTPException(409, problem)
    if problem := managed.switch_problem("app", app, body.state):
        raise HTTPException(409, problem)
    for field, value in changes.items():
        setattr(app, field, value)
    await record(session, actor=user, action="update", kind="app", name=name, after=changes)
    await session.commit()
    return {"ok": True}


@router.put("/{name}/rules")
async def set_rules(name: str, rules: list[RuleIn], session: Session, user: Admin) -> dict:
    """Replace all rules of an app."""
    app = await _get(session, name)
    if problem := managed.edit_problem("app", app):
        raise HTTPException(409, problem)
    await _replace_rules(session, app, rules)
    await record(
        session,
        actor=user,
        action="set-rules",
        kind="app",
        name=name,
        after={"rules": [r.model_dump() for r in rules]},
    )
    await session.commit()
    return {"ok": True}


@router.post("/{name}/keys", status_code=201)
async def add_key(
    name: str, body: KeyIn, response: Response, session: Session, state: State, user: Admin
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
        session, actor=user, action="add-key", kind="app", name=name, after={"prefix": row.prefix}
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
async def delete_key(name: str, key_id: str, session: Session, user: Admin) -> dict:
    """Delete a key. Apps using it get 401 within seconds."""
    app = await _get(session, name)
    row = await session.get(ApiKey, key_id)
    if row is None or row.app_id != app.id:
        raise HTTPException(404, "No such key.")
    await session.delete(row)
    await record(
        session,
        actor=user,
        action="delete-key",
        kind="app",
        name=name,
        after={"prefix": row.prefix},
    )
    await session.commit()
    return {"ok": True}


@router.delete("/{name}")
async def delete_app(name: str, session: Session, user: Admin) -> dict:
    """Delete an app, its rules and keys."""
    app = await _get(session, name)
    if problem := managed.delete_problem("app", app):
        raise HTTPException(409, problem)
    await session.delete(app)
    await record(session, actor=user, action="delete", kind="app", name=name)
    await session.commit()
    return {"ok": True}
