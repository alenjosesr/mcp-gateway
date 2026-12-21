"""Activity and Overview: every call and change, charts, and "is anything wrong?"."""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import and_, func, or_, select, text, tuple_

from mcpgw import budget, latency
from mcpgw.api.deps import Session, State, Viewer
from mcpgw.db.models import (
    ApiKey,
    App,
    CallLog,
    CallStats,
    ChangeLog,
    GatewayCopy,
    NotifyChannel,
    Server,
    ServerCopy,
    SignIn,
    SignInToken,
    ToolDefinition,
)

router = APIRouter(prefix="/api", tags=["activity"])
WINDOWS = {
    "1h": (timedelta(hours=1), "minute"),
    "24h": (timedelta(hours=24), "hour"),
    "7d": (timedelta(days=7), "hour"),
}
_ERRORS = (
    "tool_error",
    "server_down",
    "sign_in_failed",
    "timeout",
    "upstream_error",
    "blocked",
    "stale",
    "too_large",
    "bad_encoding",
    "error",
)


def _cursor(ts: datetime, call_id: uuid.UUID) -> str:
    """The opaque "next page" token: the last row's time and ID, URL-safe."""
    return base64.urlsafe_b64encode(f"{ts.isoformat()}|{call_id}".encode()).decode().rstrip("=")


def _after(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Read a token from ``_cursor``; anything else is the caller's mistake (400)."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        ts, call_id = raw.split("|")
        when = datetime.fromisoformat(ts)
        if when.tzinfo is None:
            raise ValueError("no time zone")
        return when, uuid.UUID(call_id)
    except ValueError:  # bad base64, text, time or ID all raise ValueError
        raise HTTPException(400, "This cursor isn't one the gateway gave out.") from None


@router.get("/activity/calls")
async def calls(
    session: Session,
    state: State,
    _: Viewer,
    app: str | None = None,
    server: str | None = None,
    tool: str | None = None,
    result: str | None = None,
    call: uuid.UUID | None = None,
    ts: datetime | None = None,
    before: datetime | None = None,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    """The newest calls, with filters, one page at a time. Arguments and results are never stored.

    ``call`` is one call's ID, for Try it's link to the row of the run it made.
    With ``ts``, the call's time from the run's answer, it is one primary-key
    lookup; without it (older links), only the last 24 hours are searched, as
    no index starts with the ID.
    Pages run newest first, ordered by time and then ID, so calls logged in the
    same instant keep a fixed order. ``next`` is the cursor for the following
    page, or null on the last one. A cursor points just past the last row
    shown (keyset paging), so calls arriving meanwhile don't shift later pages.
    """
    query = select(CallLog).order_by(CallLog.ts.desc(), CallLog.id.desc()).limit(limit + 1)
    if call:
        query = query.where(CallLog.id == call)
        if ts:
            query = query.where(CallLog.ts == ts)
        else:
            query = query.where(CallLog.ts >= datetime.now(UTC) - timedelta(hours=24))
    for column, value in (
        (CallLog.app, app),
        (CallLog.server, server),
        (CallLog.tool, tool),
        (CallLog.result, result),
    ):
        if value:
            query = query.where(column == value)
    if before:
        query = query.where(CallLog.ts < before)
    if cursor:
        query = query.where(tuple_(CallLog.ts, CallLog.id) < tuple_(*_after(cursor)))
    rows = (await session.scalars(query)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [
            {
                "ts": r.ts,
                "id": str(r.id),
                "app": r.app,
                # The person behind a company token, as MCPGW_LOG_PEOPLE names them.
                "person": r.person,
                # "try_it": an admin ran it from the console; then ``person`` is that admin.
                "via": r.via,
                "server": r.server,
                "tool": r.tool,
                "result": r.result,
                "detail": r.detail,
                "duration_ms": r.duration_ms,
                "gateway_copy": r.gateway_copy,
                "trace_id": r.trace_id,
                # A link to the trace in the company's tool (MCPGW_TRACE_LINK), if set.
                "trace_url": state.settings.trace_url(r.trace_id),
            }
            for r in rows
        ],
        "next": _cursor(rows[-1].ts, rows[-1].id) if more else None,
    }


@router.get("/activity/changes")
async def changes(
    session: Session,
    _: Viewer,
    limit: int = Query(default=100, le=500),
    server: str | None = None,
) -> list:
    """Who changed which setting. Never secrets.

    ``server`` keeps one server's changes and its tools' (named ``server/tool``),
    for the History on its page; without it, a server's older changes fall out
    of the newest ``limit`` once enough happens elsewhere.
    """
    query = select(ChangeLog).order_by(ChangeLog.id.desc()).limit(limit)
    if server:
        query = query.where(
            or_(
                and_(ChangeLog.kind == "server", ChangeLog.name == server),
                and_(
                    ChangeLog.kind == "tool",
                    ChangeLog.name.startswith(f"{server}/", autoescape=True),
                ),
            )
        )
    rows = (await session.scalars(query)).all()
    return [
        {
            "id": r.id,
            "ts": r.ts,
            "actor": r.actor,
            "action": r.action,
            "kind": r.kind,
            "name": r.name,
            "after": r.after,
        }
        for r in rows
    ]


@router.get("/activity/stats")
async def stats(
    session: Session,
    _: Viewer,
    window: Literal["1h", "24h", "7d"] = "1h",
    app: str | None = None,
    server: str | None = None,
) -> dict:
    """Totals and a time series for charts, from the per-minute counts.

    ``app`` and ``server`` narrow every figure to one app or one server, for the
    traffic panels on their pages. Nothing here reads the raw call log.
    """
    span, unit = WINDOWS[window]
    since = datetime.now(UTC) - span
    where = [CallStats.minute >= since]
    if app is not None:
        where.append(CallStats.app == app)
    if server is not None:
        where.append(CallStats.server == server)
    bucket = func.date_trunc(unit, CallStats.minute)
    series = (
        await session.execute(
            select(
                bucket.label("t"),
                func.sum(CallStats.count),
                func.sum(CallStats.count).filter(CallStats.result.in_(_ERRORS)),
            )
            .where(*where)
            .group_by("t")
            .order_by("t")
        )
    ).all()
    by_server = (
        await session.execute(
            select(CallStats.server, func.sum(CallStats.count))
            .where(*where)
            .group_by(CallStats.server)
            .order_by(func.sum(CallStats.count).desc())
            .limit(10)
        )
    ).all()
    by_app = (
        await session.execute(
            select(CallStats.app, func.sum(CallStats.count))
            .where(*where)
            .group_by(CallStats.app)
            .order_by(func.sum(CallStats.count).desc())
            .limit(10)
        )
    ).all()
    total = sum(int(c or 0) for _, c, _ in series)
    errors = sum(int(e or 0) for _, _, e in series)
    p95 = await _p95(session, where)
    return {
        "window": window,
        "calls": total,
        "errors": errors,
        "error_rate": round(errors / total, 4) if total else 0.0,
        "p95_ms": round(p95, 1) if p95 is not None else None,
        "series": [{"t": t, "calls": int(c or 0), "errors": int(e or 0)} for t, c, e in series],
        "by_server": [{"name": n or "-", "calls": int(c)} for n, c in by_server],
        "by_app": [{"name": n or "-", "calls": int(c)} for n, c in by_app],
    }


async def _p95(session, where: list) -> float | None:
    """The slowest 5% from the per-minute duration buckets (mcpgw.latency).

    One pass over the stats rows, adding up each bucket in its own column:
    ``sum(buckets[1]), ..., sum(buckets[29])``. Unnesting the arrays instead
    would make 29 rows out of every stats row and group them, which over a
    week is too slow. Rows from before 0003 have no buckets and add nothing.
    """
    has_buckets = CallStats.buckets.is_not(None)
    row = (
        await session.execute(
            select(
                # Postgres arrays start at 1; SQLAlchemy passes the index through as is.
                *(
                    func.coalesce(func.sum(CallStats.buckets[i]), 0)
                    for i in range(1, latency.SIZE + 1)
                ),
                func.max(CallStats.max_ms).filter(has_buckets),
            ).where(*where)
        )
    ).one()
    *counts, peak = row
    return latency.percentile([int(n) for n in counts], 0.95, peak)


@router.get("/overview")
async def overview(session: Session, state: State, _: Viewer) -> dict:
    """What needs a person first, then the numbers."""
    needs: list[dict] = []
    pending = await session.scalar(
        select(func.count()).select_from(ToolDefinition).where(ToolDefinition.state == "pending")
    )
    if pending:
        needs.append(
            {
                "kind": "approvals",
                "text": f"{pending} tool definition waits for review"
                if pending == 1
                else f"{pending} tool definitions wait for review",
                "link": "/approvals",
            }
        )
    failing = (
        await session.execute(
            select(SignIn.name, SignInToken.last_error, SignInToken.updated_at)
            .join(SignInToken, SignInToken.sign_in_id == SignIn.id)
            .where(SignInToken.failures > 0)
        )
    ).all()
    for name, error, since in failing:
        needs.append(
            {
                "kind": "sign_in",
                "text": f"{name}: {error or 'failing'}",
                "since": since,
                "link": "/sign-ins",
            }
        )
    broken = (
        await session.execute(
            select(NotifyChannel.name, NotifyChannel.last_error, NotifyChannel.last_attempt_at)
            .where(NotifyChannel.enabled, NotifyChannel.last_ok.is_(False))
            .order_by(NotifyChannel.name)
        )
    ).all()
    for name, error, since in broken:
        needs.append(
            {
                "kind": "notify",
                "text": f"Notification channel {name} can't deliver: {error or 'failing'}",
                "since": since,
                "link": "/settings#notifications",
            }
        )
    copies = (
        await session.execute(
            select(Server.name, Server.state, ServerCopy.status, ServerCopy.last_error).join(
                ServerCopy, ServerCopy.server_id == Server.id
            )
        )
    ).all()
    for name, server_state, status, error in copies:
        if server_state == "on" and status in ("down", "sign_in_failed"):
            what = "can't sign in" if status == "sign_in_failed" else "is down"
            needs.append(
                {
                    "kind": "server",
                    "text": f"{name} {what}: {error or ''}".strip(),
                    "link": f"/servers/{name}",
                }
            )
    snapshot = state.holder.current
    if snapshot:
        for server in snapshot.servers.values():
            if server.problem:
                needs.append(
                    {
                        "kind": "server",
                        "text": f"{server.name}: {server.problem}",
                        "link": f"/servers/{server.name}",
                    }
                )
        for kind, name, why in snapshot.left_out:
            needs.append(
                {
                    "kind": "left_out",
                    "text": f"{kind} {name} is left out: {why}",
                    "link": "/settings",
                }
            )
        rules = await budget.stored_rules(session)
        for app_id, app_name in (
            await session.execute(
                select(App.id, App.name).where(App.state == "on").order_by(App.name)
            )
        ).all():
            cost = budget.summary(snapshot, budget.app_snap(app_id, app_name, rules[app_id]))
            if cost["level"] == "high":
                needs.append(
                    {
                        "kind": "budget",
                        "text": f"{app_name} gets {cost['tools']} tools, about "
                        f"{round(cost['tokens'], -3):,} tokens of its model's context",
                        "link": f"/apps/{app_name}",
                    }
                )
    soon = datetime.now(UTC) + timedelta(days=14)
    expiring = (
        await session.execute(
            select(App.name, ApiKey.expires_at)
            .join(ApiKey, ApiKey.app_id == App.id)
            .where(ApiKey.expires_at < soon)
        )
    ).all()
    for name, when in expiring:
        needs.append(
            {
                "kind": "key",
                "text": f"A key of {name} expires on {when:%Y-%m-%d}",
                "link": f"/apps/{name}",
            }
        )
    counts = {"working": 0, "down": 0, "sign_in_failed": 0, "new": 0}
    for _, server_state, status, _ in copies:
        if server_state == "on":
            key = "working" if status == "up" else status
            counts[key] = counts.get(key, 0) + 1
    gateways = (
        await session.scalars(
            select(GatewayCopy).where(
                GatewayCopy.last_seen_at > datetime.now(UTC) - timedelta(minutes=2)
            )
        )
    ).all()
    first_call = await session.scalar(select(func.min(CallLog.ts)))
    checklist = {
        "server": bool(copies),
        "approved": bool(
            await session.scalar(
                select(func.count())
                .select_from(ToolDefinition)
                .where(ToolDefinition.state == "approved")
            )
        ),
        "app": bool(await session.scalar(select(func.count()).select_from(App))),
        "connected": first_call is not None,
    }
    return {
        "needs_you": needs,
        "servers": counts,
        "checklist": checklist,
        "gateways": [
            {
                "id": g.id,
                "role": g.role,
                "version": g.version,
                "last_seen_at": g.last_seen_at,
                "snapshot_loaded_at": g.snapshot_loaded_at,
            }
            for g in gateways
        ],
        "local_setup": state.settings.local_setup,
        # The add-server form offers these, with their credentials filled in (ADR section 5).
        "samples": state.settings.samples if state.settings.local_setup else [],
    }


async def database_ok(session) -> bool:
    """Whether Postgres answers, for the Settings page."""
    try:
        await session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
