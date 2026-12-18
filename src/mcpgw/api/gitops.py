"""The endpoints pipelines call with an admin key: apply, propose, export.

Why this exists: ADR sections 7, 10 and 12. ``mcpgw apply``, ``mcpgw propose``
and ``mcpgw export`` run in a pipeline, with an admin key instead of a UI login.

* **Only an admin key works here** (``AdminKey``), sent as
  ``Authorization: Bearer mgwa_…``. ``api/deps.py`` turns it into a
  ``Principal`` with ``method="admin_key"``; an app key, a company token or a
  UI session is refused. An admin key works nowhere else: the UI's endpoints
  ask for ``Viewer`` or ``Editor``, which refuse it, and ``/mcp`` only
  accepts app keys and company tokens. Admin-key requests need no CSRF header.
* A key belongs to one source and is an editor for that source only, with
  named permissions: ``plan`` for dry runs of ``/api/apply``, ``apply`` for
  real ones, ``propose`` for ``/api/propose``. Any of them may read
  ``/api/export`` for its own source.
* An expired key is refused with a message that says so.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import JSONResponse
from mcp.types import Tool
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from mcpgw import approvals, identity
from mcpgw.api.deps import AdminKey, Principal, Session, State
from mcpgw.db.models import ApiKey, Server, ToolDefinition
from mcpgw.health import add_definition
from mcpgw.notify import messages
from mcpgw.notify.outbox import enqueue
from mcpgw.registry import apply as applying
from mcpgw.registry import files
from mcpgw.registry.changes import record
from mcpgw.schema_compat import refused_inputs

router = APIRouter(prefix="/api", tags=["files"])
MAX_PROPOSED_TOOLS = 500
#: Definitions one server may have waiting for review, so propose can't flood the queue.
MAX_PENDING_PER_SERVER = 500


def _need(key: Principal, permission: str) -> None:
    if permission not in key.permissions:
        has = ", ".join(sorted(key.permissions)) or "nothing"
        raise HTTPException(403, f"This admin key may not {permission}; it may: {has}.")


@router.get("/whoami")
async def whoami(key: AdminKey, session: Session) -> dict:
    """The key's name, source, permissions and expiry, so a pipeline can check its setup."""
    row = await session.get(ApiKey, key.key_id)
    return {
        "name": row.name if row else None,
        "source": key.source,
        "permissions": sorted(key.permissions),
        "servers": list(key.servers),
        "expires_at": key.expires_at,
    }


@router.post("/apply", response_model=None)
async def apply_files(
    key: AdminKey,
    session: Session,
    state: State,
    document: Annotated[dict[str, Any], Body()],
    prune: bool = False,
    dry_run: bool = False,
) -> dict | JSONResponse:
    """Make the source's entries match the files. ``dry_run`` shows the plan, changes nothing.

    Problems come back as 422 with a location per problem, and nothing changes.
    A ``plan`` key may only make dry runs: a pull request's pipeline runs code
    nobody reviewed yet, so the key it holds must not be able to change anything.
    """
    may = key.permissions
    if "apply" not in may and not (dry_run and "plan" in may):
        if "plan" in may:
            raise HTTPException(
                403,
                "This admin key may only show the plan (--dry-run); applying needs an apply key.",
            )
        _need(key, "apply")
    try:
        result = await applying.apply(
            session,
            state.vault,
            key,
            document,
            prune=prune,
            local_setup=state.settings.local_setup,
            dry_run=dry_run,
        )
        if dry_run:
            await session.rollback()
        else:
            await session.commit()
    except files.Problems as problems:
        await session.rollback()
        return JSONResponse({"detail": problems.items}, status_code=422)
    except applying.Busy as busy:
        await session.rollback()
        raise HTTPException(409, str(busy)) from None
    except IntegrityError:
        # Applies wait for each other, but the UI can take a name or host meanwhile.
        await session.rollback()
        raise HTTPException(
            409,
            "Someone changed the same entries at the same time (a name or host was just "
            "taken). Nothing was changed; run apply again to see the new plan.",
        ) from None
    return {
        "source": result.source,
        "dry_run": dry_run,
        "prune": prune,
        "changes": [c.out() for c in result.changes],
        "unchanged": result.unchanged,
        "notes": result.notes,
        "missing": result.missing,
    }


class ProposeIn(BaseModel):
    """Tool definitions read from a test address before a rollout."""

    server: str
    url: str = Field(max_length=2000, description="Where the pipeline read them, for reviewers")
    tools: list[dict[str, Any]] = Field(max_length=MAX_PROPOSED_TOOLS)

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("enter the full test address, such as https://tickets.test/mcp")
        return value


@router.post("/propose")
async def propose(body: ProposeIn, key: AdminKey, session: Session, state: State) -> dict:
    """Put definitions up for review before the rollout, through the normal approval queue.

    The pipeline reads the tools from its test address itself, so ``control``
    never connects there and never sends a secret to it. A definition that is
    already known keeps its state; a new one is ``pending`` like a changed
    tool, and is approved on the Approvals page.
    """
    _need(key, "propose")
    server = await session.scalar(select(Server).where(Server.name == body.server))
    if server is None:
        raise HTTPException(404, f"No server is called {body.server}.")
    if server.source != key.source:
        raise HTTPException(
            403, f"The server {server.name} isn't one of {key.source}'s; this key can't propose."
        )
    try:
        tools = [Tool.model_validate(t) for t in body.tools]
    except ValidationError as error:
        raise HTTPException(422, f"Not an MCP tool list: {error.errors()[0]['msg']}") from None
    # Proposals for one server wait for each other, so the queue cap below counts
    # every committed row; two at once would each count only their own.
    await session.execute(select(Server.id).where(Server.id == server.id).with_for_update())
    by = f"{key.name} from {body.url}"[:300]
    out, waiting = [], []
    for tool in sorted(tools, key=lambda t: t.name):
        definition = approvals.definition_from_tool(tool)
        row, created, replaces = await add_definition(
            session, server, tool.name, definition, proposed_by=by
        )
        previous = await _approved(session, server, tool.name, row.id)
        out.append(
            {
                "tool": tool.name,
                "state": row.state,
                "new": created,
                "refuses_old_inputs": refused_inputs(
                    previous.definition.get("inputSchema") if previous else None,
                    definition.get("inputSchema"),
                )
                if previous
                else [],
            }
        )
        if created and row.state == "pending":
            waiting.append(messages.Reviewable(tool.name, replaces, row.hidden_chars))
    pending = await session.scalar(
        select(func.count())
        .select_from(ToolDefinition)
        .where(ToolDefinition.server_id == server.id, ToolDefinition.state == "pending")
    )
    if pending > MAX_PENDING_PER_SERVER:
        await session.rollback()  # expires ``server``: use the name from the request
        raise HTTPException(
            409,
            f"{body.server} would have {pending} definitions waiting for review; at most "
            f"{MAX_PENDING_PER_SERVER} may wait. Nothing was proposed: review or reject the "
            "waiting ones on Approvals first.",
        )
    if waiting:
        names = ",".join(sorted(t.name for t in waiting))
        await enqueue(
            session,
            messages.review_needed(server.name, waiting),
            subject=f"review:{server.name}:{names}",
            repeat=state.settings.notify_repeat,
        )
    await record(
        session,
        actor=key.name,
        action="propose",
        kind="server",
        name=server.name,
        after={"url": body.url, "new": [t["tool"] for t in out if t["new"]]},
    )
    await session.commit()
    return {"server": server.name, "tools": out}


async def _approved(session, server: Server, tool: str, not_id) -> ToolDefinition | None:
    """The newest approved definition of a tool, other than ``not_id``."""
    return await session.scalar(
        select(ToolDefinition)
        .where(
            ToolDefinition.server_id == server.id,
            ToolDefinition.original_name == tool,
            ToolDefinition.state == "approved",
            ToolDefinition.id != not_id,
        )
        .order_by(ToolDefinition.decided_at.desc())
        .limit(1)
    )


@router.get("/export")
async def export(key: AdminKey, session: Session, source: str | None = None) -> dict:
    """The approved definitions of the source's servers, for ``mcpgw export`` (the lockfile).

    Each holds only the fields its fingerprint covers. Sorted by server, tool
    and fingerprint, so the same approvals always give the same file.
    """
    if not key.permissions & set(identity.PERMISSIONS):
        raise HTTPException(403, "This admin key has no permissions.")
    source = source or key.source
    if source != key.source:
        raise HTTPException(
            403, f"This admin key belongs to {key.source}; it can export only that source."
        )
    rows = (
        await session.execute(
            select(Server.name, ToolDefinition)
            .join(ToolDefinition, ToolDefinition.server_id == Server.id)
            .where(Server.source == source, ToolDefinition.state == "approved")
        )
    ).all()
    servers: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for server, d in rows:
        servers[server][d.original_name].append(
            {
                "fingerprint": d.fingerprint,
                "exposed_name": d.exposed_name,
                "fields": sorted(d.fields),
                "definition": {k: d.definition[k] for k in sorted(d.fields) if k in d.definition},
            }
        )
    for name in (await session.scalars(select(Server.name).where(Server.source == source))).all():
        servers.setdefault(name, defaultdict(list))
    return {
        "source": source,
        "servers": {
            s: {
                "tools": {
                    t: sorted(defs, key=lambda d: d["fingerprint"])
                    for t, defs in sorted(servers[s].items())
                }
            }
            for s in sorted(servers)
        },
    }
