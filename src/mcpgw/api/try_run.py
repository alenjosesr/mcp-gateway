"""Running a tool from Try it: admins only, as the chosen app, through the real call path.

Why this exists: "explain" (``POST /api/try``) says whether an app may call a
tool; an admin sometimes needs to see what the tool actually answers (ADR
section 15). That must not become a side door, so a run here:

* goes through the same FastMCP server that serves ``/mcp``, in process, as
  the chosen app: the rule check, limits, approved definition, egress check,
  sign-in, result size cap, timeout and call log are the ones a real call
  meets. A refusal gets explain's steps, so the reason reads the same;
* never acts as another person: a server whose sign-in would act as the
  calling person (``sign_in.types.acts_as_person``) is refused before anything
  is sent;
* is logged as the admin: the call log row has ``via=try_it`` and the admin as
  ``person`` (named as ``MCPGW_LOG_PEOPLE`` says), and the change log records
  who ran which tool as which app, never the arguments;
* needs the tool's exposed name typed back as ``confirm``, its own per-admin
  limit (``MCPGW_TRY_IT_RUNS_PER_MINUTE``, 0 switches running off), and the
  usual CSRF header and ``Origin`` check of every change (``api.deps``);
* is cancelled when the browser goes away (Cancel on the page aborts the
  request); the call log then says ``cancelled``.

The token the in-process client carries is made here and never leaves the
process: nothing on ``/mcp`` accepts ``via`` or ``call_id`` from outside.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request
from fastmcp import Client, FastMCP
from fastmcp.server.auth import AccessToken
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.shared.exceptions import MCPError
from pydantic import BaseModel, Field
from sqlalchemy import select

from mcpgw.api.deps import Editor, Session
from mcpgw.db.models import App, ChangeLog
from mcpgw.gateway.calllog import observed
from mcpgw.gateway.limits import LimitReached, Limits
from mcpgw.gateway.server import GatewayState
from mcpgw.rules import explain
from mcpgw.sign_in.types import acts_as_person

router = APIRouter(prefix="/api", tags=["try it"])
VIA = "try_it"
#: Extra seconds past the server's own time limit before the run is given up.
#: The call path's limit fires first and logs ``timeout``; this only guards it.
GRACE_S = 5.0
#: Results the call path passed on; anything else is a refusal by the gateway.
_ANSWERED = {"ok", "tool_error"}


async def runner(principal: Editor) -> str:
    """Who may run tools from Try it: admins only, never viewers or admin keys.

    The one place this is decided. ``current_editor`` refuses viewers and admin
    keys (``mgwa_…``, pipelines only) with 403. The name returned is what the
    change log records and, as ``MCPGW_LOG_PEOPLE`` says, the call log's
    person: the local admin's name, or a company admin's login name
    (``preferred_username``, else email, else ``sub``).
    """
    return principal.name


Runner = Annotated[str, Depends(runner)]


@dataclass
class TryIt:
    """The call path this copy runs tools through, and the per-admin limit."""

    state: GatewayState
    mcp: FastMCP
    runs: Limits = field(default_factory=Limits)


class RunIn(BaseModel):
    """What to run: the app, the tool as apps see it, its arguments, and the typed confirmation."""

    app: str = Field(max_length=40)
    tool: str = Field(max_length=200)
    arguments: dict[str, Any] = Field(default_factory=dict)
    confirm: str = Field(
        default="", max_length=200, description="The tool's name again, as the confirmation"
    )


@router.post("/try/run")
async def run_tool(body: RunIn, request: Request, session: Session, admin: Runner) -> dict:
    """Run one tool as the chosen app, after the admin confirmed, and return what it answered."""
    try_it: TryIt = request.app.state.try_it
    settings = try_it.state.settings
    if settings.try_it_runs_per_minute == 0:
        raise HTTPException(
            403,
            "Running tools from Try it is switched off on this gateway "
            "(MCPGW_TRY_IT_RUNS_PER_MINUTE=0). Explain still works.",
        )
    if body.confirm != body.tool:
        raise HTTPException(400, f"To run it, confirm with the tool's name: {body.tool}")
    try:
        try_it.runs.take(admin, settings.try_it_runs_per_minute)
    except LimitReached as limit:
        wait = round(limit.retry_after)
        raise HTTPException(
            429,
            f"You ran {settings.try_it_runs_per_minute} tools in the last minute. "
            f"Try again in {wait} s.",
            headers={"Retry-After": str(wait)},
        ) from None
    snapshot = try_it.state.holder.current
    if snapshot is None:
        raise HTTPException(503, "The settings are still loading.")
    app = await session.scalar(select(App).where(App.name == body.app))
    if app is None:
        raise HTTPException(404, f"No app is called {body.app}.")
    tool = snapshot.tools.get(body.tool)
    server = snapshot.servers.get(tool.server) if tool else None
    if server is not None and server.sign_in and acts_as_person(server.sign_in.type):
        raise HTTPException(
            403,
            f"{server.name} signs in as the person who calls ({server.sign_in.type}). "
            "Try it never uses another person's account, so it can't run this tool.",
        )

    call_id = uuid.uuid4()
    # Written before the call, so a run is on record even if this copy stops
    # mid-call. Nothing changed that copies must reload, so no NOTIFY.
    session.add(
        ChangeLog(
            actor=admin,
            action="run-tool",
            kind="tool",
            name=body.tool,
            after={
                "app": app.name,
                "server": tool.server if tool else None,
                "tool": tool.original_name if tool else None,
                "call_id": str(call_id),
            },
        )
    )
    await session.commit()

    timeout_s = (server.timeout_s if server else 30.0) + GRACE_S
    started = time.perf_counter()
    with observed() as seen:
        outcome = await _until_disconnected(
            request, lambda: _call(try_it.mcp, app, admin, call_id, body, timeout_s)
        )
    record = next((r for r in seen if r.id == call_id), None)
    if outcome is None:  # the browser went away; nobody reads this answer
        return {"call_id": str(call_id), "result": "cancelled"}
    result, error = outcome
    code = record.result if record else "error"
    refused = code not in _ANSWERED
    answer: dict[str, Any] = {
        "call_id": str(call_id) if record else None,
        # With the ID, the call log's primary key: Activity's link finds the row at once.
        "ts": record.ts if record else None,
        "result": code,
        "detail": record.detail if record else error,
        "duration_ms": record.duration_ms
        if record
        else round((time.perf_counter() - started) * 1000, 2),
        "is_error": bool(result.is_error) if result else True,
        "content": [
            c.model_dump(mode="json", by_alias=True, exclude_none=True) for c in result.content
        ]
        if result
        else [{"type": "text", "text": error or "The call failed"}],
        "structured_content": result.structured_content if result else None,
        # A refusal reads the same as explain: each step, and which one failed.
        "steps": explain(snapshot, app.id, body.tool) if refused else None,
    }
    return answer


async def _call(mcp: FastMCP, app: App, admin: str, call_id: uuid.UUID, body: RunIn, timeout_s):
    """One call through the in-process MCP client, as ``app``, on behalf of ``admin``.

    Returns ``(result, None)`` or ``(None, message)`` when the call failed
    below the tool result (a protocol error, or the guard time ran out).
    """
    token = AccessToken(
        token="try-it-***",  # noqa: S106 - not a credential; never leaves the process
        client_id=app.name,
        scopes=[],
        expires_at=int(time.time() + timeout_s + 60),
        claims={"app_id": str(app.id), "person": admin, "via": VIA, "call_id": str(call_id)},
    )
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        with anyio.fail_after(timeout_s):
            async with Client(mcp) as client:
                return await client.call_tool_mcp(body.tool, body.arguments), None
    except MCPError as error:
        return None, str(error)
    except TimeoutError:
        return None, f"No answer within {timeout_s:.0f} s."
    finally:
        auth_context_var.reset(reset)


async def _until_disconnected(request: Request, work):
    """Await ``work()``, but cancel it if the browser goes away; ``None`` when cancelled.

    Cancel on the page aborts the request. Cancelling here ends the in-process
    MCP session, which cancels the call to the server, as an app that hangs up
    does.
    """
    out: dict[str, Any] = {}
    async with anyio.create_task_group() as tg:

        async def main() -> None:
            try:
                out["value"] = await work()
            except Exception as error:  # raised below, outside the task group
                out["error"] = error
            finally:
                tg.cancel_scope.cancel()

        async def watch() -> None:
            # The body was read already, so the next message is the disconnect.
            # (``request.is_disconnected()`` polls with a cancelled scope, which
            # never sees it through Starlette's BaseHTTPMiddleware.)
            while (await request.receive())["type"] != "http.disconnect":
                pass
            tg.cancel_scope.cancel()

        tg.start_soon(main)
        tg.start_soon(watch)
    if "error" in out:
        raise out["error"]
    return out.get("value")
