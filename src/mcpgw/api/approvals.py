"""Approvals: what changed, word by word, and who gets it if I approve. Also "who can call X?"."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from mcpgw import approvals, budget
from mcpgw.api.deps import Editor, Session, State, Viewer
from mcpgw.db.models import App, Rule, Server, ToolDefinition
from mcpgw.names import name_problem
from mcpgw.registry.changes import record
from mcpgw.rules import rule_matches
from mcpgw.schema_compat import refused_inputs

router = APIRouter(prefix="/api", tags=["approvals"])


class Decision(BaseModel):
    """Approve or reject. ``exposed_name`` renames the tool for apps."""

    exposed_name: str | None = None
    confirm_hidden_characters: bool = False


async def _apps_getting(session, server_id, original_name: str) -> list[str]:
    rows = (
        await session.execute(
            select(App.name, Rule.tools)
            .join(Rule, Rule.app_id == App.id)
            .where(Rule.server_id == server_id)
        )
    ).all()
    return sorted({name for name, tools in rows if tools is None or original_name in tools})


_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]+")


async def _taken_names(session, server_id, original_name: str) -> set[str]:
    rows = (
        (
            await session.execute(
                select(ToolDefinition.exposed_name).where(
                    ToolDefinition.server_id == server_id,
                    ToolDefinition.original_name != original_name,
                    ToolDefinition.state != "rejected",
                )
            )
        )
        .scalars()
        .all()
    )
    return set(rows)


@router.get("/approvals/count")
async def count_approvals(session: Session, _: Viewer) -> dict:
    """How many definitions wait for review, for the console's sidebar. One count query."""
    pending = await session.scalar(
        select(func.count()).select_from(ToolDefinition).where(ToolDefinition.state == "pending")
    )
    return {"pending": pending or 0}


@router.get("/approvals")
async def list_approvals(session: Session, _: Viewer) -> list[dict]:
    """Pending definitions, each with the approved one it would replace."""
    pending = (
        await session.scalars(
            select(ToolDefinition)
            .where(ToolDefinition.state == "pending")
            .order_by(ToolDefinition.first_seen_at)
        )
    ).all()
    servers = {s.id: s for s in (await session.scalars(select(Server))).all()}
    out = []
    for d in pending:
        previous = await session.scalar(
            select(ToolDefinition)
            .where(
                ToolDefinition.server_id == d.server_id,
                ToolDefinition.original_name == d.original_name,
                ToolDefinition.state == "approved",
            )
            .order_by(ToolDefinition.decided_at.desc())
            .limit(1)
        )
        taken = await _taken_names(session, d.server_id, d.original_name)
        out.append(
            {
                "id": str(d.id),
                "server": servers[d.server_id].name,
                "tool": d.original_name,
                "exposed_name": d.exposed_name,
                "first_seen_at": d.first_seen_at,
                "definition": d.definition,
                "previous": previous.definition if previous else None,
                "proposed_by": d.proposed_by,
                "refuses_old_inputs": refused_inputs(
                    previous.definition.get("inputSchema"), d.definition.get("inputSchema")
                )
                if previous
                else [],
                "hidden_characters": approvals.hidden_characters(d.definition),
                "may_change_data": approvals.may_change_data(d.definition),
                "destructive": approvals.is_destructive(d.definition),
                "apps": await _apps_getting(session, d.server_id, d.original_name),
                "name_problem": name_problem(d.exposed_name, taken, servers[d.server_id].name),
            }
        )
    return out


async def _decide(session, definition_id: str, state: str, user: str, body: Decision) -> dict:
    d = await session.get(ToolDefinition, definition_id)
    if d is None:
        raise HTTPException(404, "This definition no longer exists.")
    if state == "approved":
        if approvals.hidden_characters(d.definition) and not body.confirm_hidden_characters:
            raise HTTPException(
                409,
                "This definition contains invisible characters. Look at "
                "them and confirm separately.",
            )
        name = body.exposed_name or d.exposed_name
        server = await session.get(Server, d.server_id)
        taken = await _taken_names(session, d.server_id, d.original_name)
        problem = name_problem(name, taken, server.name)
        # ASCII only: isalnum() would accept look-alike letters from other scripts.
        if problem or not _SAFE_NAME.fullmatch(name):
            raise HTTPException(
                409,
                f"The name {name} {problem or 'has unsupported characters'}. Choose another one.",
            )
        d.exposed_name = name
    d.state, d.decided_by, d.decided_at = state, user, datetime.now(UTC)
    server = await session.get(Server, d.server_id)
    await record(
        session,
        actor=user,
        action={"approved": "approve", "rejected": "reject"}[state],
        kind="tool",
        name=f"{server.name}/{d.original_name}",
        after={"fingerprint": d.fingerprint, "state": state},
    )
    await session.commit()
    return {"ok": True}


@router.post("/approvals/{definition_id}/approve")
async def approve(definition_id: str, body: Decision, session: Session, user: Editor) -> dict:
    """Approve a definition. Apps whose rules cover the tool get it at once."""
    return await _decide(session, definition_id, "approved", user.name, body)


@router.post("/approvals/{definition_id}/reject")
async def reject(definition_id: str, session: Session, user: Editor) -> dict:
    """Keep a definition hidden."""
    return await _decide(session, definition_id, "rejected", user.name, Decision())


@router.post("/tools/{definition_id}/withdraw")
async def withdraw(definition_id: str, session: Session, user: Editor) -> dict:
    """Withdraw an approval. Apps lose the tool unless another approved definition is offered."""
    return await _decide(session, definition_id, "rejected", user.name, Decision())


async def _waiting_definitions(session, keys: set[tuple]) -> dict[tuple, dict]:
    """The definition each tool without an approved one would show: the newest pending one."""
    if not keys:
        return {}
    rows = (
        await session.scalars(
            select(ToolDefinition).where(ToolDefinition.server_id.in_({s for s, _ in keys}))
        )
    ).all()
    best: dict[tuple, ToolDefinition] = {}
    for d in rows:
        key = (d.server_id, d.original_name)
        # A rejected or withdrawn definition waits for no one; showing it would
        # label it pending.
        if key not in keys or d.state != "pending":
            continue
        old = best.get(key)
        if old is None or d.first_seen_at > old.first_seen_at:
            best[key] = d
    return {k: d.definition or {} for k, d in best.items()}


@router.get("/tools")
async def list_tools(state: State, session: Session, _: Viewer) -> list[dict]:
    """Every tool apps might see, and which apps can call it ("who can call delete_ticket?").

    A tool waiting for review has no approved definition yet; it shows the pending one,
    so its description and "may change data" marks are there before anyone approves it.
    A ``rejected`` tool (rejected or withdrawn, nothing pending) shows no definition.
    ``apps`` includes an app whose rule gives the tool only to people in some groups.
    """
    snapshot = state.holder.current
    if snapshot is None:
        return []
    tools = sorted(snapshot.tools.values(), key=lambda t: t.exposed_name)
    waiting = await _waiting_definitions(
        session, {(t.server_id, t.original_name) for t in tools if not t.definition}
    )
    out = []
    for tool in tools:
        # As the context budget counts: a rule for some groups counts, as if
        # the person were in every group, so a group-only rule isn't "nobody".
        apps = sorted(
            a.name
            for a in snapshot.apps.values()
            if rule_matches(budget.app_snap(a.id, a.name, a.rules), tool)
        )
        pending = not tool.definition
        definition = tool.definition or waiting.get((tool.server_id, tool.original_name)) or {}
        out.append(
            {
                "name": tool.exposed_name,
                "server": tool.server,
                "tool": tool.original_name,
                "state": tool.state,
                "apps": apps,
                "description": definition.get("description", ""),
                "may_change_data": approvals.may_change_data(definition) if definition else None,
                "destructive": approvals.is_destructive(definition) if definition else None,
                "definition_pending": pending and bool(definition),
            }
        )
    return out
