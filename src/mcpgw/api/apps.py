"""Apps: what each app can use (rules), its keys, limits, and how to connect it."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from mcpgw import identity
from mcpgw.api.deps import Admin, Session, State
from mcpgw.db.models import ApiKey, App, Rule, Server
from mcpgw.names import check_name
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
    name: str = ""


#: The environment variable the project ``.mcp.json`` reads the key from.
KEY_VARIABLE = "MCPGW_KEY"


def connect_snippets(public_url: str, key: str) -> dict[str, str]:
    """Ready-to-copy settings for common MCP clients.

    ``claude_code_project`` is a ``.mcp.json`` for a project folder. Such files
    are usually committed, so it never holds the key: Claude Code fills in
    ``${MCPGW_KEY}`` from the environment.
    """
    url = f"{public_url}/mcp"
    return {
        "claude_code": f"claude mcp add --transport http gateway {url} "
        f'--header "Authorization: Bearer {key}"',
        "claude_code_project": json.dumps(
            {
                "mcpServers": {
                    "gateway": {
                        "type": "http",
                        "url": url,
                        "headers": {"Authorization": f"Bearer ${{{KEY_VARIABLE}}}"},
                    }
                }
            },
            indent=2,
        ),
        "cursor": (
            '{\n  "mcpServers": {\n    "gateway": {\n      "url": "' + url + '",\n'
            '      "headers": { "Authorization": "Bearer ' + key + '" }\n    }\n  }\n}'
        ),
        "vscode": (
            '{\n  "servers": {\n    "gateway": {\n      "type": "http",\n      "url": "'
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
async def list_apps(session: Session, _: Admin) -> list[dict]:
    """Every app with its rules and when it last connected."""
    apps = (await session.scalars(select(App).order_by(App.name))).all()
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
    return {
        "name": app.name,
        "title": app.title,
        "owner": app.owner,
        "state": app.state,
        "calls_per_minute": app.calls_per_minute,
        "source": app.source,
        "rules": await _rules_out(session, app),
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
    }


@router.patch("/{name}")
async def change_app(name: str, body: AppPatch, session: Session, user: Admin) -> dict:
    """Change an app, or switch it off."""
    app = await _get(session, name)
    changes = body.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(app, field, value)
    await record(session, actor=user, action="update", kind="app", name=name, after=changes)
    await session.commit()
    return {"ok": True}


@router.put("/{name}/rules")
async def set_rules(name: str, rules: list[RuleIn], session: Session, user: Admin) -> dict:
    """Replace all rules of an app."""
    app = await _get(session, name)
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
    await session.commit()
    _no_store(response)
    return {
        "key": key,
        "key_prefix": row.prefix,
        "expires_at": row.expires_at,
        "connect": connect_snippets(state.settings.public_url, key),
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
    await session.delete(app)
    await record(session, actor=user, action="delete", kind="app", name=name)
    await session.commit()
    return {"ok": True}
