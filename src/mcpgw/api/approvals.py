"""Approvals: what changed, word by word, and who gets it if I approve. Also "who can call X?"."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from mcpgw import approvals
from mcpgw.api.deps import Admin, Session, State
from mcpgw.db.models import App, Rule, Server, ToolDefinition
from mcpgw.names import name_problem
from mcpgw.registry.changes import record
from mcpgw.rules import rule_matches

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


@router.get("/approvals")
async def list_approvals(session: Session, _: Admin) -> list[dict]:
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
async def approve(definition_id: str, body: Decision, session: Session, user: Admin) -> dict:
    """Approve a definition. Apps whose rules cover the tool get it at once."""
    return await _decide(session, definition_id, "approved", user, body)


@router.post("/approvals/{definition_id}/reject")
async def reject(definition_id: str, session: Session, user: Admin) -> dict:
    """Keep a definition hidden."""
    return await _decide(session, definition_id, "rejected", user, Decision())


@router.post("/tools/{definition_id}/withdraw")
async def withdraw(definition_id: str, session: Session, user: Admin) -> dict:
    """Withdraw an approval. Apps lose the tool unless another approved definition is offered."""
    return await _decide(session, definition_id, "rejected", user, Decision())


@router.get("/tools")
async def list_tools(state: State, _: Admin) -> list[dict]:
    """Every tool apps might see, and which apps can call it ("who can call delete_ticket?")."""
    snapshot = state.holder.current
    if snapshot is None:
        return []
    out = []
    for tool in sorted(snapshot.tools.values(), key=lambda t: t.exposed_name):
        apps = sorted(a.name for a in snapshot.apps.values() if rule_matches(a, tool))
        definition = tool.definition or {}
        out.append(
            {
                "name": tool.exposed_name,
                "server": tool.server,
                "tool": tool.original_name,
                "state": tool.state,
                "apps": apps,
                "description": definition.get("description", ""),
                "may_change_data": approvals.may_change_data(definition) if definition else None,
            }
        )
    return out
