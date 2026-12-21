"""Health checks and tool listing, run by the control role (ADR sections 12 and 13).

Why this exists: a model that is offered a broken tool will call it, fail and
try again. So ``control`` checks every server copy every 30 seconds, and reads
its tools at once on the first check, after an outage, on a version change,
and every 5 minutes. Rules that keep this honest:

* only a failed check takes a copy out of use; silence never does;
* 3 failures in a row mark a copy down, 1 success brings it back;
* if the sign-in fails, the copy is marked "can't sign in", not "down";
* if more than half of all servers (and at least 3) fail within a minute, we
  suspect ourselves and mark none of them down;
* work is shared between control copies with ``FOR UPDATE SKIP LOCKED``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx2
from sqlalchemy import delete, func, select, update

from mcpgw import approvals
from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.models import AllowedHost, CopyTool, Server, ServerCopy, SignIn, ToolDefinition
from mcpgw.egress import EgressDenied, HostRule, check_url, host_of
from mcpgw.logs import alert
from mcpgw.names import exposed_tool_name
from mcpgw.notify import messages
from mcpgw.notify.outbox import enqueue
from mcpgw.redact import Redactor
from mcpgw.registry.changes import notify
from mcpgw.registry.snapshot import _sign_in, binding_problem
from mcpgw.settings import Settings
from mcpgw.sign_in.headers import sign
from mcpgw.sign_in.renewal import SignInFailed, TokenKeeper
from mcpgw.tls import TLS
from mcpgw.upstream import (
    StatusLog,
    certificate_refused,
    check_client,
    diagnose_certificate,
    negotiated_protocol,
)

log = logging.getLogger("mcpgw.health")
FAILURES_TO_DOWN = 3
BATCH = 10


@dataclass
class Step:
    """One line of the step-by-step result the UI shows ("✓ Got a token, 59 min left")."""

    ok: bool
    text: str
    hint: str | None = None


@dataclass
class CheckResult:
    """The outcome of one check of one copy."""

    reachable: bool = False
    signed_in: bool = True
    tools: list = field(default_factory=list)
    tools_read: bool = False
    protocol: str | None = None
    server_version: str | None = None
    error: str | None = None
    steps: list[Step] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Reachable, signed in, and the tools were read."""
        return self.reachable and self.signed_in and self.error is None


def _status_code(error: BaseException) -> int | None:
    seen = set()
    stack: list[BaseException] = [error]
    while stack:
        e = stack.pop()
        if id(e) in seen:
            continue
        seen.add(id(e))
        if isinstance(e, httpx2.HTTPStatusError):
            return e.response.status_code
        if isinstance(e, BaseExceptionGroup):
            stack.extend(e.exceptions)
        stack.extend(x for x in (e.__cause__, e.__context__) if x is not None)
    return None


async def probe(
    url: str,
    sign_in_row: SignIn | None,
    vault: Vault,
    keeper: TokenKeeper,
    hosts: dict[str, HostRule],
    *,
    local_setup: bool,
    list_tools: bool = True,
    known_version: str | None = None,
    server_name: str | None = None,
) -> CheckResult:
    """Check one address with one sign-in, step by step. Shared by the timer and the UI's Test.

    With ``server_name``, a sign-in whose secrets aren't tied to this address
    (for example a new address an admin hasn't confirmed) stops the check
    before anything is sent: the timer must not leak a token either.
    """
    result = CheckResult()
    try:
        await check_url(url, hosts, local_setup=local_setup)
        result.steps.append(Step(True, f"Found {host_of(url)}"))
    except EgressDenied as denied:
        result.error = str(denied)
        result.steps.append(Step(False, str(denied)))
        return result
    sign_in = _sign_in(sign_in_row, vault) if sign_in_row else None
    if sign_in is not None and server_name is not None:
        if problem := binding_problem(sign_in, server_name, url):
            result.signed_in = False
            result.error = problem
            result.steps.append(Step(False, problem, "Fix it on the server's page."))
            return result
    headers: dict[str, str] = {}
    redact = Redactor(sign_in.all_secrets() if sign_in else [])
    token = None
    try:
        signed = await sign(sign_in, keeper)
        token = signed.token
        headers = signed.headers
        redact = Redactor(signed.secrets)
        if signed.token:
            left = signed.token.expires_at - datetime.now(UTC)
            host = host_of(str(sign_in.settings.token_url))
            result.steps.append(
                Step(
                    True,
                    f"Got a token from {host}, {max(0, int(left.total_seconds() // 60))} min left",
                )
            )
    except SignInFailed as failed:
        result.signed_in = False
        result.error = f"can't sign in: {failed}"
        fetches = sign_in.type == "service_token"
        result.steps.append(
            Step(
                False,
                f"Couldn't get a token: {failed}" if fetches else f"Couldn't sign in: {failed}",
                "Check the token URL, client ID and secret."
                if fetches
                else "Check the sign-in's files and certificate.",
            )
        )
    # Without a working sign-in, the server is still checked with the company
    # authority only, to tell "can't sign in" from "down".
    tls = signed.tls if result.signed_in else TLS(sign_in.settings.ca_pem) if sign_in else None
    for attempt in (1, 2):
        status = StatusLog()
        mark = len(result.steps)
        try:
            async with check_client(url, headers, tls=tls, status=status) as client:
                result.reachable = True
                result.protocol = negotiated_protocol(client)
                info = client.server_info
                result.server_version = info.version if info else None
                result.steps.append(
                    Step(
                        True,
                        f"Server speaks MCP {client.protocol_version}"
                        + (f", version {info.version}" if info else ""),
                    )
                )
                # Read the tools on request, and always when the server's version changed.
                version_changed = (
                    known_version is not None and result.server_version != known_version
                )
                if (list_tools or version_changed) and result.signed_in:
                    result.tools = await client.list_tools()
                    result.tools_read = True
                    result.steps.append(Step(True, f"Listed {len(result.tools)} tools"))
            if token is not None and sign_in is not None and result.signed_in:
                keeper.worked(sign_in.id, token)
            break
        except Exception as error:
            code = status.error() or _status_code(error)
            message = redact.text(str(error) or type(error).__name__)[:300]
            refused = certificate_refused(error)
            if refused:
                refused = f"The server refused the client certificate ({refused})"
            elif code is None and result.signed_in:  # a sign-in failure already says why
                refused = await diagnose_certificate(url, tls)
            if refused:
                result.reachable, result.signed_in = True, False
                result.error = refused[0].lower() + refused[1:]
                result.steps.append(
                    Step(
                        False,
                        refused,
                        "Add the client certificate the server expects to the sign-in."
                        if tls is None or not tls.cert_pem
                        else "Check that the server trusts this client certificate.",
                    )
                )
                break
            if code == 401 and attempt == 1 and token is not None and sign_in is not None:
                # Same rule as for calls: a refused token is renewed once.
                try:
                    fresh = await keeper.renew_after_refusal(sign_in, token)
                except SignInFailed as failed:
                    result.reachable, result.signed_in = True, False
                    result.error = f"the server refused the token, and renewing failed: {failed}"
                    result.steps.append(
                        Step(
                            False,
                            f"The server refused the token, and renewing it failed: {failed}",
                            "Check the token service and the sign-in's client ID and secret.",
                        )
                    )
                    break
                if fresh is not None:
                    token = fresh
                    signed = await sign(sign_in, keeper, token=fresh)
                    headers = signed.headers
                    redact = Redactor(signed.secrets)
                    del result.steps[mark:]
                    result.steps.append(Step(True, "The server refused the token; got a new one"))
                    continue
            if code in (401, 403):
                result.reachable = True
                result.signed_in = False
                hint = (
                    "The sign-in works, but may not list tools. Ask the owner for the right scope."
                    if code == 403 and headers
                    else "Check the sign-in settings."
                )
                result.error = f"the server refused the sign-in ({code})"
                result.steps.append(Step(False, f"The server refused the sign-in ({code})", hint))
            elif code is not None:
                result.reachable = True
                result.error = f"the server answered {code}"
                result.steps.append(
                    Step(
                        False,
                        f"The server answered HTTP {code}: {message}",
                        "Is this the MCP address? It often ends in /mcp.",
                    )
                )
            elif result.reachable:
                result.error = f"listing tools failed: {message}"
                result.steps.append(Step(False, f"Listing tools failed: {message}"))
            else:
                result.error = f"can't connect: {message}"
                hint = None
                if "localhost" in url or "127.0.0.1" in url:
                    hint = (
                        "Inside a container, localhost means the container itself. "
                        "Try host.containers.internal."
                    )
                result.steps.append(
                    Step(False, f"Can't connect to {host_of(url)}: {message}", hint)
                )
        break
    return result


async def add_definition(
    session, server: Server, tool_name: str, definition: dict, *, proposed_by: str | None = None
) -> tuple[ToolDefinition, bool, bool]:
    """Find or store one definition of a tool. New ones start ``pending`` (``approved`` on
    ``on_change: accept``). Returns ``(row, created, replaces_an_approved_one)``.

    Shared by the health checks and ``mcpgw propose``, so a definition proposed
    before a rollout is the same row the server offers after it.
    """
    fp = approvals.fingerprint(definition)
    existing = await session.scalar(
        select(ToolDefinition).where(
            ToolDefinition.server_id == server.id,
            ToolDefinition.original_name == tool_name,
            ToolDefinition.fingerprint == fp,
        )
    )
    if existing is not None:
        return existing, False, False
    approved_name = await session.scalar(
        select(ToolDefinition.exposed_name)
        .where(
            ToolDefinition.server_id == server.id,
            ToolDefinition.original_name == tool_name,
            ToolDefinition.state == "approved",
        )
        .limit(1)
    )
    # Only the newest pending definition per tool is kept, so a description
    # with today's date in it can't fill the queue. A health check replaces
    # only what servers offered, never a proposal: the live version would
    # otherwise delete it within minutes (#39). Proposals are capped per server.
    stale = delete(ToolDefinition).where(
        ToolDefinition.server_id == server.id,
        ToolDefinition.original_name == tool_name,
        ToolDefinition.state == "pending",
    )
    if proposed_by is None:
        stale = stale.where(ToolDefinition.proposed_by.is_(None))
    await session.execute(stale)
    auto = server.on_change == "accept"
    row = ToolDefinition(
        server_id=server.id,
        original_name=tool_name,
        exposed_name=approved_name or exposed_tool_name(server.name, tool_name),
        fingerprint=fp,
        fields=list(approvals.FINGERPRINT_FIELDS),
        definition=definition,
        hidden_chars=bool(approvals.hidden_characters(definition)),
        state="approved" if auto else "pending",
        decided_by="on_change: accept" if auto else None,
        decided_at=datetime.now(UTC) if auto else None,
        proposed_by=proposed_by,
    )
    session.add(row)
    await session.flush()
    return row, True, approved_name is not None


async def record_tools(
    session,
    server: Server,
    copy: ServerCopy,
    tools: list,
    waiting: list[messages.Reviewable] | None = None,
) -> bool:
    """Store what a copy offers now. New definitions start ``pending`` (or ``approved`` on
    ``on_change: accept``). Returns True if anything apps could see changed.

    New pending definitions are appended to ``waiting``, for the review notification."""
    changed = False
    offered: set[uuid.UUID] = set()
    for tool in tools:
        definition = approvals.definition_from_tool(tool)
        existing, created, replaces = await add_definition(session, server, tool.name, definition)
        if created:
            changed = True
            if waiting is not None and existing.state == "pending":
                waiting.append(messages.Reviewable(tool.name, replaces, existing.hidden_chars))
        offered.add(existing.id)
    current = set(
        (
            await session.scalars(select(CopyTool.definition_id).where(CopyTool.copy_id == copy.id))
        ).all()
    )
    if current != offered:
        changed = True
        await session.execute(delete(CopyTool).where(CopyTool.copy_id == copy.id))
        for definition_id in offered:
            session.add(CopyTool(copy_id=copy.id, definition_id=definition_id))
    return changed


class HealthChecker:
    """Picks due copies, checks them, and stores the result."""

    def __init__(self, settings: Settings, db: Database, vault: Vault, keeper: TokenKeeper):
        self.settings = settings
        self.db = db
        self.vault = vault
        self.keeper = keeper
        self._task: asyncio.Task | None = None
        self._self_doubt_alerted = False

    def start(self) -> None:
        """Start checking in the background."""
        self._task = asyncio.create_task(self._loop(), name="health-checks")

    async def stop(self) -> None:
        """Stop checking."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        while True:
            try:
                due = await self._claim_due()
                if due:
                    await asyncio.gather(*(self.check(copy_id) for copy_id in due))
            except Exception:
                log.exception("Health check round failed")
            await asyncio.sleep(1.0)

    async def _claim_due(self) -> list[uuid.UUID]:
        """Claim due checks; other control copies skip the rows we locked."""
        now = datetime.now(UTC)
        async with self.db.session() as session, session.begin():
            rows = (
                (
                    await session.execute(
                        select(ServerCopy.id)
                        .join(Server, Server.id == ServerCopy.server_id)
                        .where(ServerCopy.next_check_at <= now, Server.state.in_(("on", "draft")))
                        .order_by(ServerCopy.next_check_at)
                        .limit(BATCH)
                        .with_for_update(of=ServerCopy, skip_locked=True)
                    )
                )
                .scalars()
                .all()
            )
            if rows:
                await session.execute(
                    update(ServerCopy)
                    .where(ServerCopy.id.in_(rows))
                    .values(next_check_at=now + self.settings.health_interval)
                )
        return list(rows)

    async def _hosts(self, session) -> dict[str, HostRule]:
        return {
            h.host: HostRule(h.host, h.kind, h.allow_http)
            for h in (await session.scalars(select(AllowedHost))).all()
        }

    async def check(self, copy_id: uuid.UUID, *, read_tools: bool = False) -> CheckResult | None:
        """Check one copy now and store the outcome. ``read_tools`` forces a tool listing."""
        async with self.db.session() as session:
            copy = await session.get(ServerCopy, copy_id)
            if copy is None:
                return None
            server = await session.get(Server, copy.server_id)
            sign_in = await session.get(SignIn, server.sign_in_id) if server.sign_in_id else None
            hosts = await self._hosts(session)
            self.keeper.hosts = hosts
            needs_tools = (
                read_tools
                or copy.status != "up"
                or copy.tools_read_at is None
                or copy.tools_read_at < datetime.now(UTC) - self.settings.tools_interval
            )
            url, was_status, old_version = copy.url, copy.status, copy.server_version
            server_name = server.name
        result = await probe(
            url,
            sign_in,
            self.vault,
            self.keeper,
            hosts,
            local_setup=self.settings.local_setup,
            list_tools=needs_tools,
            known_version=old_version,
            server_name=server_name,
        )
        await self._store(copy_id, result, was_status, url, server.sign_in_id)
        return result

    async def _store(
        self,
        copy_id: uuid.UUID,
        result: CheckResult,
        was_status: str,
        url: str,
        sign_in_id: uuid.UUID | None,
    ) -> None:
        now = datetime.now(UTC)
        async with self.db.session() as session, session.begin():
            copy = await session.get(ServerCopy, copy_id, with_for_update=True)
            if copy is None:
                return
            server = await session.get(Server, copy.server_id)
            if copy.url != url or server.sign_in_id != sign_in_id:
                # An admin changed the address or the sign-in while we checked.
                # This result is about the old one; the change asked for a new check.
                return
            copy.last_check_at = now
            before = copy.status  # read under the row lock, so two checks can't both report it
            changed = False
            waiting: list[messages.Reviewable] = []
            if result.ok:
                copy.status, copy.failures, copy.sign_in_failures = "up", 0, 0
                copy.last_ok_at, copy.last_error = now, None
                copy.protocol, copy.server_version = result.protocol, result.server_version
                if result.tools_read:
                    copy.tools_read_at = now
                    changed = await record_tools(session, server, copy, result.tools, waiting)
            elif not result.signed_in:
                copy.sign_in_failures += 1
                copy.last_error = result.error
                if copy.sign_in_failures >= FAILURES_TO_DOWN or copy.status == "new":
                    copy.status = "sign_in_failed"
            else:
                copy.failures += 1
                copy.last_error = result.error
                if copy.failures >= FAILURES_TO_DOWN or copy.status == "new":
                    if copy.status != "new" and await self._suspect_ourselves(session, now):
                        log.warning(
                            "Many servers failed together; not marking %s down", server.name
                        )
                    else:
                        copy.status = "down"
            if server.state == "on":
                await self._notify(session, server.name, before, copy, waiting)
            if copy.status != was_status or changed:
                await notify(session, "health")
                log.info(
                    "Copy status",
                    extra={"server": server.name, "status": copy.status, "error": copy.last_error},
                )

    async def _notify(
        self,
        session,
        server: str,
        was_status: str,
        copy: ServerCopy,
        waiting: list[messages.Reviewable],
    ) -> None:
        """Queue notifications in this transaction: tools to review, down, back up."""
        repeat = self.settings.notify_repeat
        if waiting:
            names = ",".join(sorted(t.name for t in waiting))
            await enqueue(
                session,
                messages.review_needed(server, waiting),
                subject=f"review:{server}:{names}",
                repeat=repeat,
            )
        if copy.status == was_status:
            return
        if copy.status in ("down", "sign_in_failed"):
            message = messages.server_down(server, copy.status, copy.last_error)
        elif copy.status == "up" and was_status in ("down", "sign_in_failed"):
            message = messages.server_back(server)
        else:
            return
        await enqueue(session, message, subject=f"server:{copy.id}", repeat=repeat)

    async def _suspect_ourselves(self, session, now: datetime) -> bool:
        """More than half of all servers (and at least 3) unreachable in the last minute."""
        total = await session.scalar(
            select(func.count()).select_from(Server).where(Server.state == "on")
        )
        # Only servers that are on, like ``total``: broken drafts must not hide an outage.
        failing = await session.scalar(
            select(func.count(func.distinct(ServerCopy.server_id)))
            .join(Server, Server.id == ServerCopy.server_id)
            .where(
                Server.state == "on",
                ServerCopy.failures > 0,
                ServerCopy.last_check_at > now - timedelta(minutes=1),
            )
        )
        doubt = failing >= 3 and failing * 2 > total
        if doubt and not self._self_doubt_alerted:
            self._self_doubt_alerted = True
            alert(
                "servers_failing_together",
                "More than half of all servers failed within a minute. Suspecting our own "
                "network; no server is marked down until they recover or an admin decides.",
                failing=failing,
                total=total,
            )
            await enqueue(
                session,
                messages.many_servers_failing(failing, total),
                subject="many-servers-failing",
                repeat=self.settings.notify_repeat,
            )
        elif not doubt:
            if self._self_doubt_alerted:
                await enqueue(
                    session,
                    messages.servers_recovered(),
                    subject="many-servers-failing",
                    repeat=self.settings.notify_repeat,
                )
            self._self_doubt_alerted = False
        return doubt
