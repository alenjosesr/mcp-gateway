"""The read-only snapshot each gateway copy keeps in memory, and how it is loaded.

Why this exists: a call reads the snapshot, never the database (ADR section 4).
So calls keep working while Postgres is briefly away, and a call can't see half
of a change: the loader reads everything in one ``REPEATABLE READ`` transaction.

One bad entry must not stop everything: a server whose stored data can't be
read is left out and listed in ``left_out`` for the UI. Entries written by a
newer release (``min_format`` above ours) are left out the same way.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from mcpgw import approvals
from mcpgw.crypto import KeyError_, Secret, Vault
from mcpgw.db import models as m
from mcpgw.egress import HostRule
from mcpgw.sign_in.types import parse_settings

log = logging.getLogger("mcpgw.snapshot")


@dataclass(frozen=True)
class SignInSnap:
    """A sign-in with its secrets decrypted, ready to build request headers."""

    id: uuid.UUID
    name: str
    type: str
    settings: Any
    values: dict[str, Secret]
    header_secrets: dict[str, Secret]
    bound: dict[str, Any]
    used_by: frozenset[str]
    version: str  # changes on every save; a token fetched for an older version is dropped

    def all_secrets(self) -> list[str]:
        """Every secret value, for the redactor."""
        return [s.reveal() for s in (*self.values.values(), *self.header_secrets.values())]


@dataclass(frozen=True)
class CopySnap:
    """One server copy as the gateway needs it."""

    id: uuid.UUID
    url: str
    status: str
    protocol: str | None
    last_error: str | None


@dataclass(frozen=True)
class ServerSnap:
    """A server that is switched on, with its copies and sign-in."""

    id: uuid.UUID
    name: str
    title: str
    owner: str
    timeout_s: float
    max_in_flight: int
    hide_errors: bool
    sign_in: SignInSnap | None
    copies: tuple[CopySnap, ...]
    problem: str | None = None  # why calls can't go through, even though it is on
    description: str = ""  # written by an admin; apps' instructions quote its first line


@dataclass(frozen=True)
class ToolSnap:
    """A tool an app might call. ``state`` is ``ok`` when calls can go through."""

    server_id: uuid.UUID
    server: str
    original_name: str
    exposed_name: str
    state: str  # ok, needs_review, rejected, server_down, sign_in_failed, blocked
    definition_id: uuid.UUID | None = None
    definition: dict[str, Any] | None = None
    copies: tuple[uuid.UUID, ...] = ()
    ever_approved: bool = False


@dataclass(frozen=True)
class RuleSnap:
    """App may use ``tools`` (None = all approved) on one server."""

    server_id: uuid.UUID
    tools: frozenset[str] | None
    groups: frozenset[str] | None


@dataclass(frozen=True)
class AppSnap:
    """An app that is switched on, with its rules."""

    id: uuid.UUID
    name: str
    calls_per_minute: int
    rules: tuple[RuleSnap, ...]


@dataclass(frozen=True)
class KeySnap:
    """An app key: which app it belongs to and when it expires."""

    id: uuid.UUID
    app_id: uuid.UUID
    expires_at: datetime


@dataclass(frozen=True)
class Snapshot:
    """Everything a call needs. Replaced as a whole, never changed in place."""

    loaded_at: datetime
    servers: dict[str, ServerSnap] = field(default_factory=dict)
    tools: dict[str, ToolSnap] = field(default_factory=dict)
    apps: dict[uuid.UUID, AppSnap] = field(default_factory=dict)
    keys: dict[str, KeySnap] = field(default_factory=dict)
    #: (issuer, client ID) → the app a company token with that client ID is for.
    clients: dict[tuple[str, str], uuid.UUID] = field(default_factory=dict)
    hosts: dict[str, HostRule] = field(default_factory=dict)
    left_out: tuple[tuple[str, str, str], ...] = ()
    #: Server name → tool definitions waiting for review, for the metric of that
    #: name. Read with the rest, so no copy has to ask the database for it.
    pending_review: dict[str, int] = field(default_factory=dict)


#: Types whose token comes from elsewhere (a token service, a file the platform
#: replaces): a new address needs an admin's confirmation, not the secret again.
TOKEN_TYPES = ("service_token", "token_file")


def binding_problem(sign_in: SignInSnap, server: str, url: str) -> str | None:
    """Secrets are tied to where they may be sent (ADR section 9)."""
    bound = sign_in.bound
    has_sent_secret = sign_in.type in ("fixed", "basic") or bool(sign_in.header_secrets)
    if sign_in.type == "service_token" and bound.get("token_url") != str(
        sign_in.settings.token_url
    ):
        return "The token URL changed. Enter the client secret again."
    if server not in sign_in.used_by:
        return f"The sign-in {sign_in.name} may not be used by this server."
    if bound.get("servers", {}).get(server) != url and (
        has_sent_secret or sign_in.type in TOKEN_TYPES
    ):
        if sign_in.type in TOKEN_TYPES and not sign_in.header_secrets:
            return "The server address changed. An admin must confirm the new address."
        return "The server address changed. Enter the secret again."
    return None


def _sign_in(row: m.SignIn, vault: Vault) -> SignInSnap:
    settings = parse_settings({**row.settings, "type": row.type})
    blob = vault.decrypt_json(row.secret) if row.secret else {}
    values = {k: Secret(v) for k, v in blob.get("values", {}).items()}
    headers = {k: Secret(v) for k, v in blob.get("headers", {}).items()}
    return SignInSnap(
        id=row.id,
        name=row.name,
        type=row.type,
        settings=settings,
        values=values,
        header_secrets=headers,
        bound=blob.get("bound", {}),
        used_by=frozenset(row.used_by or ()),
        version=row.updated_at.isoformat(),
    )


def _tools_for(
    server: ServerSnap, defs: list[m.ToolDefinition], offered: dict[uuid.UUID, set[uuid.UUID]]
) -> list[ToolSnap]:
    working = {c.id for c in server.copies if c.status == "up"}
    by_tool: dict[str, list[m.ToolDefinition]] = defaultdict(list)
    for d in defs:
        by_tool[d.original_name].append(d)
    out = []
    for name, versions in by_tool.items():
        offers = [
            approvals.Offer(
                d.id, d.state, d.decided_at, frozenset(offered.get(d.id, set()) & working)
            )
            for d in versions
        ]
        current = approvals.choose_current(offers)
        ever = any(d.state == "approved" for d in versions)
        newest = max(versions, key=lambda d: d.decided_at or d.first_seen_at)
        if server.problem:
            state = "blocked"
        elif current is not None:
            chosen = next(d for d in versions if d.id == current.definition_id)
            out.append(
                ToolSnap(
                    server.id,
                    server.name,
                    name,
                    chosen.exposed_name,
                    "ok",
                    chosen.id,
                    chosen.definition,
                    tuple(sorted(current.working_copies)),
                    ever,
                )
            )
            continue
        elif not working:
            failed = any(c.status == "sign_in_failed" for c in server.copies)
            state = "sign_in_failed" if failed else "server_down"
        elif any(d.state == "pending" for d in versions):
            state = "needs_review"
        else:
            # Only rejected or withdrawn definitions: nobody is asked to review it,
            # so the UI must not say it is waiting (ADR section 12).
            state = "rejected"
        out.append(
            ToolSnap(server.id, server.name, name, newest.exposed_name, state, ever_approved=ever)
        )
    return out


async def load(conn: AsyncConnection, vault: Vault, code_format: int = m.CODE_FORMAT) -> Snapshot:
    """Read a complete snapshot. Call inside a ``REPEATABLE READ`` read-only transaction."""
    left_out: list[tuple[str, str, str]] = []

    async def rows(model):
        return (await conn.execute(select(model))).all()

    sign_ins: dict[uuid.UUID, SignInSnap] = {}
    for r in await rows(m.SignIn):
        if r.min_format > code_format:
            left_out.append(("sign_in", r.name, "written by a newer release"))
            continue
        try:
            sign_ins[r.id] = _sign_in(r, vault)
        except (KeyError_, ValueError, TypeError) as error:
            left_out.append(("sign_in", r.name, f"can't be read: {error}"))

    copies: dict[uuid.UUID, list[CopySnap]] = defaultdict(list)
    for c in await rows(m.ServerCopy):
        copies[c.server_id].append(
            CopySnap(c.id, c.url, c.status if c.tools_read_at else "new", c.protocol, c.last_error)
        )
    offered: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for ct in await rows(m.CopyTool):
        offered[ct.definition_id].add(ct.copy_id)
    defs: dict[uuid.UUID, list[m.ToolDefinition]] = defaultdict(list)
    for d in await rows(m.ToolDefinition):
        defs[d.server_id].append(d)

    servers: dict[str, ServerSnap] = {}
    tools: dict[str, ToolSnap] = {}
    pending: dict[str, int] = {}
    for s in await rows(m.Server):
        if waiting := sum(d.state == "pending" for d in defs.get(s.id, ())):
            pending[s.name] = waiting  # as the Overview counts them: every server
        if s.state != "on":
            continue
        if s.min_format > code_format:
            left_out.append(("server", s.name, "written by a newer release"))
            continue
        sign_in = sign_ins.get(s.sign_in_id) if s.sign_in_id else None
        if s.sign_in_id and sign_in is None:
            left_out.append(("server", s.name, "its sign-in can't be read"))
            continue
        server_copies = tuple(copies.get(s.id, ()))
        problem = None
        if sign_in is not None:
            for c in server_copies:
                problem = problem or binding_problem(sign_in, s.name, c.url)
        snap = ServerSnap(
            s.id,
            s.name,
            s.title,
            s.owner,
            s.timeout_s,
            s.max_in_flight,
            s.hide_errors,
            sign_in,
            server_copies,
            problem,
            s.description or "",
        )
        servers[s.name] = snap
        for t in _tools_for(snap, defs.get(s.id, []), offered):
            if t.exposed_name in tools:
                left_out.append(("tool", t.exposed_name, "name used twice"))
                continue
            tools[t.exposed_name] = t

    rules: dict[uuid.UUID, list[RuleSnap]] = defaultdict(list)
    for r in await rows(m.Rule):
        if r.min_format > code_format:
            continue  # leaving a rule out only ever removes access
        rules[r.app_id].append(
            RuleSnap(
                r.server_id,
                frozenset(r.tools) if r.tools is not None else None,
                frozenset(r.groups) if r.groups else None,
            )
        )
    apps: dict[uuid.UUID, AppSnap] = {}
    for a in await rows(m.App):
        if a.state == "on" and a.min_format <= code_format:
            apps[a.id] = AppSnap(a.id, a.name, a.calls_per_minute, tuple(rules.get(a.id, ())))
    keys = {
        k.hash: KeySnap(k.id, k.app_id, k.expires_at)
        for k in await rows(m.ApiKey)
        if k.kind == "app" and k.app_id in apps
    }
    clients = {
        (c.issuer, c.client_id): c.app_id for c in await rows(m.AppClient) if c.app_id in apps
    }
    hosts = {h.host: HostRule(h.host, h.kind, h.allow_http) for h in await rows(m.AllowedHost)}
    for kind, name, why in left_out:
        log.warning("Left %s %s out of the snapshot: %s", kind, name, why)
    return Snapshot(
        datetime.now(UTC),
        servers,
        tools,
        apps,
        keys,
        clients,
        hosts,
        tuple(left_out),
        pending,
    )
