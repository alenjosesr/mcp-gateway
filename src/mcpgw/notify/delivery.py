"""Send queued notifications from ``control`` copies, with retries and egress checks.

Why this exists: gateway copies must never wait for Slack, so only ``control``
sends. Several ``control`` copies share the outbox the way they share health
checks (ADR section 13): each claims due rows with ``FOR UPDATE SKIP LOCKED``
and pushes their next attempt time forward by a lease before sending, then
commits. No lock is held during the HTTP request, and a copy that dies
mid-send leaves the row to be retried by another copy after the lease.
Delivery is at least once; each body carries an ``id`` receivers can use to
drop a repeat. Times come from the database's clock, so copies whose clocks
differ still agree on what is due.

Every send ends within ``SEND_DEADLINE`` (15 s), well inside the 60 s lease,
so a receiver that answers one byte at a time can't make the lease run out
and the row be sent twice at once. Up to ``CONCURRENCY`` rows are sent at the
same time, and claiming goes on while they are, so one slow receiver doesn't
hold up the others.

A failed send is retried after ``MCPGW_NOTIFY_RETRY``, doubling up to an hour,
until ``MCPGW_NOTIFY_ATTEMPTS`` is reached; then the row is ``failed``. A
receiver that answers 4xx (other than 408 and 429) won't change its mind, so
that fails at once, and so does a row that can't be read (its channel's
address can't be decrypted, or the message can't be decoded): retrying would
only fail the same way. ``claim`` enforces the attempt limit too, so a row
whose last attempt never finished is marked failed rather than tried forever.
Every outcome is stored on the channel for the UI.

A webhook channel may have a signing secret. Each message then carries
``X-MCPGW-Timestamp`` (Unix seconds) and ``X-MCPGW-Signature: v1=<hex>``, the
HMAC-SHA256 of ``"<timestamp>.<body>"`` with the secret, so the receiver can
tell the message came from this gateway and wasn't replayed much later
(README, "Notifications"). Slack checks its own webhook addresses instead.

Webhook addresses are outbound requests from inside the network, so they go
through the same egress rules as servers (ADR section 21): allowed hosts
only, public hosts must resolve to public addresses, link-local and metadata
addresses are always blocked, redirects are never followed, 15 s at most.
The address itself is a secret (a Slack webhook URL is enough to post), so it
is never logged or shown; errors name only the host.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx2
from sqlalchemy import delete, func, select, update

from mcpgw import __version__
from mcpgw.crypto import Vault
from mcpgw.db.engine import Database
from mcpgw.db.models import AllowedHost, ApiKey, App, NotifyChannel, NotifyOutbox
from mcpgw.egress import EgressDenied, HostRule, check_url, host_of, http_client
from mcpgw.notify import messages
from mcpgw.notify.messages import Message
from mcpgw.notify.outbox import enqueue
from mcpgw.redact import Redactor
from mcpgw.settings import Settings

log = logging.getLogger("mcpgw.notify")
BATCH = 20
#: A claimed row is retried by another copy after this long. Longer than a send can take.
LEASE = timedelta(seconds=60)
#: The longest any one read may take.
TIMEOUT_S = 10.0
#: The longest a whole send may take (egress check, connect, answer). Well under LEASE.
SEND_DEADLINE_S = 15.0
#: How many rows one control copy sends at the same time.
CONCURRENCY = 10
TIMESTAMP_HEADER = "X-MCPGW-Timestamp"
SIGNATURE_HEADER = "X-MCPGW-Signature"
MAX_BACKOFF = timedelta(hours=1)
#: Keys that expire within this long are reported (the same rule as Overview).
KEY_WARNING = timedelta(days=14)
#: An expiring key is reported again at most once a day.
KEY_REPEAT = timedelta(days=1)
#: Advisory lock id for the key scan ("mcpgwkey" in hex, any constant would do).
KEY_SCAN_LOCK = 0x6D637067776B6579
#: Sent and failed messages are kept this long for the UI, then deleted.
KEEP = timedelta(days=30)


@dataclass(frozen=True)
class Outcome:
    """The result of one delivery attempt. ``error`` is safe to show and store."""

    ok: bool
    error: str | None = None
    retry: bool = True


def backoff(attempts: int, first: timedelta) -> timedelta:
    """How long to wait after the ``attempts``-th failure: first, 2x, 4x … up to an hour."""
    return min(first * (2 ** min(max(0, attempts - 1), 20)), MAX_BACKOFF)


def signature(secret: str, timestamp: int, body: bytes) -> str:
    """``v1=`` and the hex HMAC-SHA256 of ``"<timestamp>.<body>"``, the signature header value."""
    signed = f"{timestamp}.".encode() + body
    return "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()


def body_for(kind: str, message: Message, *, gateway: str, delivery_id: str) -> dict:
    """The JSON a channel of this kind expects."""
    if kind == "slack":
        return messages.slack_body(message, gateway=gateway)
    return messages.webhook_body(
        message, gateway=gateway, delivery_id=delivery_id, at=datetime.now(UTC)
    )


async def send(
    kind: str,
    url: str,
    message: Message,
    *,
    hosts: dict[str, HostRule],
    local_setup: bool,
    gateway: str,
    delivery_id: str,
    secret: str | None = None,
) -> Outcome:
    """POST one message to one channel address, under the egress rules, in 15 s at most.

    With ``secret`` (webhook channels only), the message is signed.
    """
    host = host_of(url)
    redact = Redactor([v for v in (url, url.split("://", 1)[-1], secret) if v])
    try:
        payload = body_for(kind, message, gateway=gateway, delivery_id=delivery_id)
        body = json.dumps(payload, separators=(",", ":")).encode()
    except (TypeError, ValueError, AttributeError) as error:
        detail = type(error).__name__
        return Outcome(False, f"the message can't be turned into a body ({detail})", False)
    headers = {"User-Agent": f"mcp-gateway/{__version__}", "Content-Type": "application/json"}
    if secret and kind == "webhook":
        now = int(time.time())
        headers |= {TIMESTAMP_HEADER: str(now), SIGNATURE_HEADER: signature(secret, now, body)}
    try:
        # The per-read timeout alone lets a receiver that sends a byte every few
        # seconds keep the request open past the lease; this caps the whole send.
        async with asyncio.timeout(SEND_DEADLINE_S):
            await check_url(url, hosts, local_setup=local_setup)
            async with (
                http_client(timeout=httpx2.Timeout(TIMEOUT_S)) as client,
                client.stream("POST", url, content=body, headers=headers) as response,
            ):
                code = response.status_code
    except EgressDenied as denied:
        return Outcome(False, str(denied))
    except (TimeoutError, httpx2.TimeoutException):
        return Outcome(False, f"{host} didn't answer in time ({SEND_DEADLINE_S:.0f} s at most)")
    except httpx2.HTTPError as error:
        detail = redact.text(str(error) or type(error).__name__)[:200]
        return Outcome(False, f"can't connect to {host}: {detail}")
    if 200 <= code < 300:
        return Outcome(True)
    if 300 <= code < 400:
        return Outcome(
            False, f"{host} answered with a redirect (HTTP {code}), which is never followed", False
        )
    return Outcome(False, f"{host} answered HTTP {code}", code >= 500 or code in (408, 429))


async def allowed_hosts(session) -> dict[str, HostRule]:
    """The allowed hosts as egress rules, read fresh (a host may have been added a moment ago)."""
    return {
        h.host: HostRule(h.host, h.kind, h.allow_http)
        for h in (await session.scalars(select(AllowedHost))).all()
    }


def record_outcome(channel: NotifyChannel, outcome: Outcome, now: datetime) -> None:
    """Keep the latest delivery's outcome on the channel, for the UI."""
    channel.last_attempt_at, channel.last_ok, channel.last_error = now, outcome.ok, outcome.error
    if outcome.ok:
        channel.last_ok_at = now


class Notifier:
    """Claims due outbox rows and sends them; also reports expiring keys. Control only."""

    def __init__(self, settings: Settings, db: Database, vault: Vault, *, interval: float = 1.0):
        self.settings, self.db, self.vault, self.interval = settings, db, vault, interval
        self._task: asyncio.Task | None = None
        self._sending: set[asyncio.Task] = set()

    def start(self) -> None:
        """Start sending in the background."""
        self._task = asyncio.create_task(self._loop(), name="notifications")

    async def stop(self) -> None:
        """Stop sending. A row being sent is retried after its lease."""
        tasks = [t for t in (self._task, *self._sending) if t]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _loop(self) -> None:
        last_hourly = 0.0
        loop = asyncio.get_running_loop()
        while True:
            try:
                # Claim only what we can send now; rows still being sent keep their
                # slots, and the others are claimed on the next round.
                free = CONCURRENCY - len(self._sending)
                if free > 0:
                    for row_id, attempt in await self.claim(limit=min(BATCH, free)):
                        task = asyncio.create_task(
                            self.deliver(row_id, attempt), name=f"notify-{row_id}"
                        )
                        self._sending.add(task)
                        task.add_done_callback(self._sent)
                if loop.time() - last_hourly > 3600:
                    await self.report_expiring_keys()
                    await self.prune()
                    last_hourly = loop.time()
            except Exception:
                log.exception("Notification round failed")
            await asyncio.sleep(self.interval)

    def _sent(self, task: asyncio.Task) -> None:
        self._sending.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            # A database error, say. The row is tried again after its lease, and
            # claim marks it failed once it is out of attempts.
            log.warning("Couldn't finish a notification delivery: %r", error)

    async def claim(self, limit: int = BATCH) -> list[tuple[int, int]]:
        """Claim due rows; other control copies skip the rows we locked. Returns (id, attempt).

        A due row that is already out of attempts (its last attempt never
        finished) is marked failed here instead, and so is never tried again.
        """
        attempts = self.settings.notify_attempts
        due = (NotifyOutbox.state == "pending") & (NotifyOutbox.next_attempt_at <= func.now())
        async with self.db.session() as session, session.begin():
            gave_up = (
                await session.execute(
                    update(NotifyOutbox)
                    .where(due, NotifyOutbox.attempts >= attempts)
                    .values(state="failed", last_error=_unfinished(attempts))
                    .returning(NotifyOutbox.channel_id)
                )
            ).all()
            if gave_up:
                await session.execute(
                    update(NotifyChannel)
                    .where(NotifyChannel.id.in_({r.channel_id for r in gave_up}))
                    .values(
                        last_attempt_at=func.now(),
                        last_ok=False,
                        last_error=_unfinished(attempts),
                    )
                )
            rows = (
                await session.execute(
                    select(NotifyOutbox.id, NotifyOutbox.attempts)
                    .where(due, NotifyOutbox.attempts < attempts)
                    .order_by(NotifyOutbox.id)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            if rows:
                await session.execute(
                    update(NotifyOutbox)
                    .where(NotifyOutbox.id.in_([r.id for r in rows]))
                    .values(next_attempt_at=func.now() + LEASE, attempts=NotifyOutbox.attempts + 1)
                )
        return [(r.id, r.attempts + 1) for r in rows]

    async def deliver(self, row_id: int, attempt: int) -> None:
        """Send one claimed row and store the outcome, unless another copy took it over."""
        # Read what we need, then let the connection go: a slow receiver must not hold it.
        async with self.db.session() as session:
            row = await session.get(NotifyOutbox, row_id)
            channel = await session.get(NotifyChannel, row.channel_id) if row else None
            if row is None or channel is None:
                return
            channel_id, kind, enabled, message = (
                channel.id,
                channel.kind,
                channel.enabled,
                row.message,
            )
            sealed = (channel.url, channel.secret)
            hosts = await allowed_hosts(session)
        outcome = await self._attempt(row_id, kind, enabled, sealed, message, hosts)
        now = datetime.now(UTC)
        last = not outcome.retry or attempt >= self.settings.notify_attempts
        values: dict = {"last_error": outcome.error}
        if outcome.ok:
            values.update(state="sent", sent_at=now)
        elif last:
            values.update(state="failed")
        else:
            values.update(next_attempt_at=func.now() + backoff(attempt, self.settings.notify_retry))
        async with self.db.session() as session, session.begin():
            done = await session.execute(
                update(NotifyOutbox)
                .where(
                    NotifyOutbox.id == row_id,
                    NotifyOutbox.state == "pending",
                    NotifyOutbox.attempts == attempt,
                )
                .values(**values)
            )
            if done.rowcount == 0:
                return  # the lease ran out and another copy took the row over
            channel = await session.get(NotifyChannel, channel_id)
            if channel is not None:
                record_outcome(channel, outcome, now)
        log.info(
            "Notification sent" if outcome.ok else "Notification failed",
            extra={
                "channel": str(channel_id),
                "delivery": row_id,
                "attempt": attempt,
                "error": outcome.error,
                "gave_up": not outcome.ok and last,
            },
        )

    async def _attempt(
        self,
        row_id: int,
        kind: str,
        enabled: bool,
        sealed: tuple[bytes, bytes | None],
        message: object,
        hosts: dict[str, HostRule],
    ) -> Outcome:
        """One delivery attempt. A row that can't be read fails for good, without a retry."""
        if not enabled:
            return Outcome(False, "the channel was switched off", retry=False)
        try:
            url, secret = unseal(self.vault, *sealed)
        except Exception:
            return Outcome(False, UNREADABLE_CHANNEL, retry=False)
        try:
            decoded = Message.from_json(message)  # type: ignore[arg-type]
        except Exception as error:
            text = f"this message can't be read ({type(error).__name__}), so it isn't sent"
            return Outcome(False, text, retry=False)
        return await send(
            kind,
            url,
            decoded,
            hosts=hosts,
            local_setup=self.settings.local_setup,
            gateway=self.settings.ui_url or self.settings.public_url,
            delivery_id=f"{row_id}",
            secret=secret,
        )

    async def report_expiring_keys(self) -> None:
        """Queue an alert for every app key that expires within 14 days, once a day each."""
        now = datetime.now(UTC)
        async with self.db.session() as session, session.begin():
            # Control copies that start together would both find "nothing sent yet";
            # taking turns means the second one sees the first one's messages.
            await session.execute(select(func.pg_advisory_xact_lock(KEY_SCAN_LOCK)))
            keys = (
                await session.execute(
                    select(ApiKey.id, ApiKey.name, ApiKey.expires_at, App.name)
                    .join(App, App.id == ApiKey.app_id)
                    .where(ApiKey.expires_at < now + KEY_WARNING, ApiKey.expires_at > now)
                )
            ).all()
            for key_id, key_name, expires_at, app in keys:
                await enqueue(
                    session,
                    messages.key_expiring(app, key_name, expires_at),
                    subject=f"key:{key_id}",
                    repeat=KEY_REPEAT,
                )

    async def prune(self) -> None:
        """Delete sent and failed messages older than ``KEEP``."""
        async with self.db.session() as session, session.begin():
            await session.execute(
                delete(NotifyOutbox).where(
                    NotifyOutbox.state != "pending",
                    NotifyOutbox.created_at < datetime.now(UTC) - KEEP,
                )
            )


UNREADABLE_CHANNEL = (
    "the channel's address or signing secret can't be decrypted with the configured "
    "keys; enter the address again"
)


def _unfinished(attempts: int) -> str:
    return f"gave up after {attempts} attempts; the last one never finished"


def unseal(vault: Vault, url: bytes, secret: bytes | None) -> tuple[str, str | None]:
    """A channel's address and signing secret, decrypted."""
    return vault.decrypt(url).decode(), vault.decrypt(secret).decode() if secret else None


async def send_now(
    settings: Settings, vault: Vault, session, channel: NotifyChannel, message: Message
) -> Outcome:
    """Send straight away, outside the outbox (the UI's "Send test"), and store the outcome.

    The session's transaction ends before the request, so a slow receiver
    doesn't hold a database connection; the outcome is written afterwards.
    Commits.
    """
    channel_id, kind = channel.id, channel.kind
    hosts = await allowed_hosts(session)
    try:
        url, secret = unseal(vault, channel.url, channel.secret)
    except Exception:
        url = secret = None
    await session.rollback()
    if url is None:
        outcome = Outcome(False, UNREADABLE_CHANNEL, retry=False)
    else:
        outcome = await send(
            kind,
            url,
            message,
            hosts=hosts,
            local_setup=settings.local_setup,
            gateway=settings.ui_url or settings.public_url,
            delivery_id=f"test-{uuid.uuid4().hex[:12]}",
            secret=secret,
        )
    row = await session.get(NotifyChannel, channel_id)
    if row is not None:
        record_outcome(row, outcome, datetime.now(UTC))
        await session.commit()
    return outcome
