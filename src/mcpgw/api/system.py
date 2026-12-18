"""Try it (why can or can't this app call this tool?) and Settings (allowed hosts, our copies)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from mcpgw import __version__
from mcpgw.api.deps import Editor, Session, State, Viewer
from mcpgw.db.models import AllowedHost, App, GatewayCopy, NotifyChannel
from mcpgw.names import check_name
from mcpgw.registry.changes import record
from mcpgw.rules import explain
from mcpgw.sign_in.types import acts_as_person

router = APIRouter(prefix="/api", tags=["system"])


class TryIn(BaseModel):
    """The app and the tool name as apps see it."""

    app: str
    tool: str


class HostIn(BaseModel):
    """An allowed host, and the sources whose files may use it (``ui`` is the web UI)."""

    host: str
    kind: Literal["internal", "public"] = "internal"
    allow_http: bool = False
    sources: list[str] | None = Field(
        default=None, description="Keep the current list when left out; new hosts get ['ui']"
    )

    @field_validator("sources")
    @classmethod
    def _sources(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        for source in value:
            check_name("Source", source)
        return sorted(set(value))


@router.post("/try")
async def try_it(body: TryIn, session: Session, state: State, _: Viewer) -> dict:
    """Explain the decision step by step, without calling anything."""
    app = await session.scalar(select(App).where(App.name == body.app))
    if app is None:
        raise HTTPException(404, f"No app is called {body.app}.")
    snapshot = state.holder.current
    if snapshot is None:
        raise HTTPException(503, "The settings are still loading.")
    steps = explain(snapshot, app.id, body.tool)
    return {
        "steps": steps,
        "allowed": all(s["ok"] for s in steps),
        "tool": served_tool(snapshot, body.tool, state.settings.try_it_runs_per_minute),
    }


def served_tool(snapshot, name: str, runs_per_minute: int) -> dict | None:
    """The definition apps are served for ``name``, and whether Try it may run it.

    The page builds the arguments form from ``input_schema`` and shows the
    annotations before asking to confirm. ``cannot_run`` says why a run would
    be refused before anything is sent (``api/try_run.py``).
    """
    tool = snapshot.tools.get(name)
    if tool is None:
        return None
    server = snapshot.servers.get(tool.server)
    definition = tool.definition or {}
    cannot_run = None
    if runs_per_minute == 0:
        cannot_run = "Running tools from Try it is switched off on this gateway."
    elif server is not None and server.sign_in and acts_as_person(server.sign_in.type):
        cannot_run = (
            f"{tool.server} signs in as the person who calls. Try it never uses "
            "another person's account."
        )
    return {
        "server": tool.server,
        "name": tool.original_name,
        "title": definition.get("title"),
        "description": definition.get("description"),
        "input_schema": definition.get("inputSchema") or {"type": "object", "properties": {}},
        "annotations": definition.get("annotations") or {},
        "timeout_s": server.timeout_s if server else None,
        "cannot_run": cannot_run,
    }


async def _company_login(state) -> dict:
    """Company login for the console and for apps: what is set up, and whether it answers."""
    s = state.settings
    answers = None
    if state.console is not None:
        answers = bool(await state.console.discovery.document())
    return {
        "issuer": s.oidc_issuer,
        "preset": s.oidc_preset,
        "apps": s.oidc_issuer is not None,
        "console": s.console_login,
        "name": s.ui_oidc_name if s.console_login else None,
        "client_id": s.ui_oidc_client_id,
        "admin_groups": s.admin_groups,
        "viewer_groups": s.viewer_groups,
        "answers": answers,
    }


@router.get("/settings")
async def settings_page(session: Session, state: State, _: Viewer) -> dict:
    """Allowed hosts, our own copies, and how this installation runs.

    Never a secret: the metrics token and the proxy address (which may carry a
    password) are reported only as on or off.
    """
    hosts = (await session.scalars(select(AllowedHost).order_by(AllowedHost.host))).all()
    channels: dict[str, list[str]] = {}
    for host, name in await session.execute(
        select(NotifyChannel.host, NotifyChannel.name).order_by(NotifyChannel.name)
    ):
        channels.setdefault(host, []).append(name)
    copies = (await session.scalars(select(GatewayCopy).order_by(GatewayCopy.id))).all()
    recent = datetime.now(UTC) - timedelta(minutes=2)
    s = state.settings
    return {
        "version": __version__,
        "hosts": [
            {
                "host": h.host,
                "kind": h.kind,
                "allow_http": h.allow_http,
                "sources": h.sources,
                "channels": channels.get(h.host, []),
            }
            for h in hosts
        ],
        "copies": [
            {
                "id": c.id,
                "role": c.role,
                "version": c.version,
                "last_seen_at": c.last_seen_at,
                "snapshot_loaded_at": c.snapshot_loaded_at,
                "up": c.last_seen_at > recent,
            }
            for c in copies
        ],
        "runtime": {
            "public_url": s.public_url,
            "ui_url": s.ui_url,
            "audience": s.audience,
            "max_stale": str(s.max_stale),
            "log_days": s.log_days,
            "log_people": s.log_people,
            "local_setup": s.local_setup,
            "company_login": await _company_login(state),
            "metrics": s.metrics_token is not None,
            "trace_link": s.trace_link,
            "proxy": s.proxy is not None,
            "secrets_dir": str(s.secrets_dir),
            "notify_retry": str(s.notify_retry),
            "notify_attempts": s.notify_attempts,
            "notify_repeat": str(s.notify_repeat),
        },
        "left_out": [
            list(x) for x in (state.holder.current.left_out if state.holder.current else ())
        ],
    }


@router.post("/settings/hosts", status_code=201)
async def add_host(body: HostIn, session: Session, user: Editor) -> dict:
    """Allow the gateway to connect to a host."""
    host = body.host.strip().lower()
    if not host or "/" in host or ":" in host:
        raise HTTPException(400, "Enter a host name only, such as tickets.example.com.")
    row = await session.get(AllowedHost, host)
    if row is None:
        session.add(
            AllowedHost(
                host=host,
                kind=body.kind,
                allow_http=body.allow_http,
                sources=body.sources if body.sources is not None else ["ui"],
            )
        )
    else:
        row.kind, row.allow_http = body.kind, body.allow_http
        if body.sources is not None:
            # A notification channel's mark (``channel:<name>``) isn't a source; it stays.
            marks = {x for x in row.sources if x.startswith("channel:")}
            row.sources = sorted(set(body.sources) | marks)
    await record(
        session,
        actor=user.name,
        action="allow-host",
        kind="host",
        name=host,
        after=body.model_dump(),
    )
    await session.commit()
    return {"ok": True}


@router.delete("/settings/hosts/{host}")
async def remove_host(host: str, session: Session, user: Editor) -> dict:
    """Stop allowing a host. Servers on it stop working at once."""
    row = await session.get(AllowedHost, host)
    if row is None:
        raise HTTPException(404, "No such host.")
    await session.delete(row)
    await record(session, actor=user.name, action="remove-host", kind="host", name=host)
    await session.commit()
    return {"ok": True}
