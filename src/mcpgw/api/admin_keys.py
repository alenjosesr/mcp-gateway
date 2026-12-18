"""Admin keys on the Settings page: make one for a pipeline, see them, revoke one.

Why this exists: ADR section 10, "Scripts use an admin key with named
permissions, an expiry date and one source". Only a logged-in admin (never a
viewer, never an admin key) makes or revokes them; a key is shown once and
stored as a hash, like an app key, and every change is in the change log.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from mcpgw import identity
from mcpgw.api.deps import Editor, Session, Viewer
from mcpgw.db.models import ApiKey, Server
from mcpgw.names import check_name
from mcpgw.registry.changes import record

router = APIRouter(prefix="/api/admin-keys", tags=["admin keys"])


class AdminKeyIn(BaseModel):
    """A new admin key: who it is for, its source, what it may do, how long it lives."""

    name: str = Field(min_length=1, max_length=100)
    source: str
    permissions: list[Literal["plan", "apply", "propose"]] = Field(min_length=1)
    days: int = Field(default=90, ge=1, le=366)
    servers: list[str] = Field(
        default_factory=list,
        description="Servers of other sources that this key's rules may name too",
    )

    @field_validator("source")
    @classmethod
    def _source(cls, value: str) -> str:
        check_name("Source", value)
        if value == "ui":
            raise ValueError("the source 'ui' means the web UI; choose the files' own name")
        return value


def _out(row: ApiKey, now: datetime) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "prefix": row.prefix,
        "source": row.source,
        "permissions": row.permissions or [],
        "servers": row.servers or [],
        "expires_at": row.expires_at,
        "expired": row.expires_at <= now,
        "expires_soon": (row.expires_at - now).days < 14,
        "created_at": row.created_at,
        "last_used_at": row.last_used_at,
    }


@router.get("")
async def list_admin_keys(session: Session, _: Viewer) -> list[dict]:
    """Every admin key, never the key itself."""
    rows = (
        await session.scalars(
            select(ApiKey).where(ApiKey.kind == "admin").order_by(ApiKey.source, ApiKey.name)
        )
    ).all()
    now = datetime.now(UTC)
    return [_out(r, now) for r in rows]


@router.post("", status_code=201)
async def add_admin_key(
    body: AdminKeyIn, response: Response, session: Session, user: Editor
) -> dict:
    """Make an admin key. The answer holds the key once; it is never shown again."""
    if body.servers:
        known = set((await session.scalars(select(Server.name))).all())
        if unknown := sorted(set(body.servers) - known):
            raise HTTPException(400, f"No server is called {', '.join(unknown)}.")
    row, key = await identity.create_admin_key(
        session,
        name=body.name,
        source=body.source,
        permissions=list(body.permissions),
        days=body.days,
        servers=body.servers,
    )
    await record(
        session,
        actor=user.name,
        action="create",
        kind="admin_key",
        name=body.name,
        after={
            "prefix": row.prefix,
            "source": body.source,
            "permissions": sorted(set(body.permissions)),
            "servers": sorted(set(body.servers)),
            "days": body.days,
        },
    )
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"key": key, **_out(row, datetime.now(UTC))}


@router.delete("/{key_id}")
async def revoke_admin_key(key_id: str, session: Session, user: Editor) -> dict:
    """Revoke an admin key. The next request with it is refused."""
    try:
        row = await session.get(ApiKey, uuid.UUID(key_id))
    except ValueError:
        row = None
    if row is None or row.kind != "admin":
        raise HTTPException(404, "No such admin key.")
    await session.delete(row)
    await record(
        session,
        actor=user.name,
        action="revoke",
        kind="admin_key",
        name=row.name,
        after={"prefix": row.prefix, "source": row.source},
    )
    await session.commit()
    return {"ok": True}
