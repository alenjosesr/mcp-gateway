"""The one renewal path for every token that expires (ADR section 9).

Why this exists: some token services cancel the previous token on each fetch.
If two gateway copies renew at once, one of them stores a cancelled token. So
every renewal takes a row lock in Postgres and first checks whether another
copy already renewed. In the ADR's test, 16 parallel requests in two processes
caused 16 renewals without the lock and 1 with it.

What callers see:

* fresh token in memory → used at once;
* in the last 20% of its life → used, and renewed in the background;
* expired or missing → callers wait for one shared renewal;
* the token service fails → the old token is used while still valid, and
  attempts back off (1, 2, 4 … 60 s; after 3 refusals, every 15 minutes);
* Postgres is down → renewed in memory by each copy, except for tokens where a
  fetch cancels the old one, which must wait for the lock;
* the sign-in was saved → a token fetched for the old version is never used.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from mcpgw import telemetry
from mcpgw.crypto import Secret, Vault
from mcpgw.db.engine import Database
from mcpgw.db.models import AllowedHost, SignIn, SignInToken
from mcpgw.egress import EgressDenied, HostRule, check_url
from mcpgw.logs import alert
from mcpgw.notify import messages
from mcpgw.notify.outbox import enqueue
from mcpgw.registry.snapshot import SignInSnap
from mcpgw.sign_in.service_token import (
    Fetched,
    FetchError,
    credential,
    fetch_token,
    resource_urls,
)

_DB_DOWN = (DBAPIError, OSError, TimeoutError, PoolTimeout)
log = logging.getLogger("mcpgw.renewal")
REFUSED_LIMIT = 3
REFUSED_RETRY = timedelta(minutes=15)
REVOKED_PER_MINUTE = 5


def resources(sign_in: SignInSnap) -> list[str]:
    """The servers a sign-in's token is for: the confirmed address of each one using it.

    The ``resource`` field of a token request (RFC 8707). Adding a server to a
    sign-in, or confirming a new address, saves the sign-in, so the next token
    is fetched for the new list.
    """
    servers = sign_in.bound.get("servers", {})
    return resource_urls(url for name, url in servers.items() if name in sign_in.used_by)


class SignInFailed(Exception):
    """No usable token. The message is safe to show and log (secrets removed)."""


@dataclass
class Cached:
    """A token in memory, tagged with the sign-in version it was fetched for."""

    token: Secret
    issued_at: datetime
    expires_at: datetime
    generation: int
    version: str

    def usable_until(self) -> datetime:
        """Treat a token as expired 30 s early, or 10% early if it lives under 5 minutes."""
        life = self.expires_at - self.issued_at
        margin = life * 0.1 if life < timedelta(minutes=5) else timedelta(seconds=30)
        return self.expires_at - margin

    def renew_from(self) -> datetime:
        """Start background renewal at 80% of the token's life."""
        return self.issued_at + (self.expires_at - self.issued_at) * 0.8


@dataclass
class _Retry:
    """A failed fetch while Postgres was away: when this process may try again."""

    failures: int
    at: datetime
    error: str


def _backoff(failures: int, refused: bool) -> timedelta:
    if refused and failures >= REFUSED_LIMIT:
        return REFUSED_RETRY
    base = min(60.0, 2.0 ** max(failures - 1, 0))
    return timedelta(seconds=base * random.uniform(0.75, 1.25))


def _may_stand_in(
    token: Cached | None, sign_in: SignInSnap, refused_generation: int | None
) -> bool:
    """Whether an old token may be used because renewing it failed.

    Up to its real expiry, so also in the last 30 s (or 10%) that
    ``usable_until`` keeps free for renewing: renewing failed, and a token the
    server probably still accepts beats a certain failure. Never a token the
    server has just refused, nor one fetched for another version of the sign-in.
    """
    return (
        token is not None
        and token.version == sign_in.version
        and token.generation != refused_generation
        and datetime.now(UTC) < token.expires_at
    )


class TokenKeeper:
    """Holds the tokens of one process and renews them through the shared lock."""

    def __init__(
        self,
        db: Database,
        vault: Vault,
        *,
        local_setup: bool = False,
        notify_repeat: timedelta = timedelta(minutes=30),
    ):
        self.db = db
        self.notify_repeat = notify_repeat
        self.vault = vault
        self.local_setup = local_setup
        self.hosts: dict[str, HostRule] = {}
        self._cache: dict[uuid.UUID, Cached] = {}
        self._locks: dict[uuid.UUID, asyncio.Lock] = {}
        self._background: dict[uuid.UUID, asyncio.Task] = {}
        self._forced: dict[uuid.UUID, deque[float]] = {}  # when renewals after a 401 started
        self._worked: dict[uuid.UUID, int] = {}  # sign-in -> generation a server accepted
        self._retry: dict[uuid.UUID, _Retry] = {}  # only while Postgres is away
        self.fetches = 0  # for tests and metrics

    def forget(self, sign_in_id: uuid.UUID) -> None:
        """Drop a token from memory, for example after its sign-in was saved.

        A background renewal still running with the old settings is stopped, so
        callers with the new settings don't wait behind it for the lock.
        """
        self._cache.pop(sign_in_id, None)
        self._retry.pop(sign_in_id, None)
        if task := self._background.pop(sign_in_id, None):
            task.cancel()

    def worked(self, sign_in_id: uuid.UUID, token: Cached) -> None:
        """Note that a server accepted this token, so a later 401 means it was revoked."""
        self._worked[sign_in_id] = token.generation

    def peek(self, sign_in_id: uuid.UUID) -> Cached | None:
        """The token in memory, if any, without renewing."""
        return self._cache.get(sign_in_id)

    async def get(self, sign_in: SignInSnap) -> Cached:
        """A valid token for this sign-in, renewing it if needed."""
        now = datetime.now(UTC)
        cached = self._cache.get(sign_in.id)
        if cached and cached.version == sign_in.version and now < cached.usable_until():
            if now >= cached.renew_from():
                self._renew_in_background(sign_in)
            return cached
        async with self._lock(sign_in.id):
            cached = self._cache.get(sign_in.id)
            if cached and cached.version == sign_in.version and now < cached.usable_until():
                return cached
            return await self._renew(sign_in, refused_generation=None)

    async def renew_after_refusal(self, sign_in: SignInSnap, used: Cached) -> Cached | None:
        """The server answered 401 to a token that should be valid: renew once.

        A token that a server accepted before and now refuses was revoked: it is
        renewed at once, up to 5 times a minute per sign-in in this process. The
        cap is for a server with one bad replica that refuses valid tokens:
        without it, every call that reaches that replica would fetch. It allows
        a few in a row, because real revocations can come seconds apart (build
        log 15). A token refused on first use points to a server that always
        says 401, so those renewals happen at most once a minute and can't flood
        the token service. Returns ``None`` when throttled.
        """
        revoked = self._worked.get(sign_in.id) == used.generation
        if not self._may_renew_after_refusal(sign_in.id, revoked):
            return self._replaced(sign_in, used)
        async with self._lock(sign_in.id):
            if replaced := self._replaced(sign_in, used):
                return replaced  # someone already replaced it
            recent = self._forced.setdefault(sign_in.id, deque(maxlen=REVOKED_PER_MINUTE))
            recent.append(time.monotonic())
            return await self._renew(sign_in, refused_generation=used.generation)

    def _may_renew_after_refusal(self, sign_in_id: uuid.UUID, revoked: bool) -> bool:
        recent = self._forced.get(sign_in_id)
        if not recent:
            return True
        now = time.monotonic()
        if revoked:
            return len(recent) < REVOKED_PER_MINUTE or now - recent[0] >= 60
        return now - recent[-1] >= 60

    def _replaced(self, sign_in: SignInSnap, used: Cached) -> Cached | None:
        """The token in memory, if it replaced ``used`` and belongs to these settings."""
        current = self._cache.get(sign_in.id)
        if current and current.version == sign_in.version and current.generation != used.generation:
            return current
        return None

    def _lock(self, sign_in_id: uuid.UUID) -> asyncio.Lock:
        return self._locks.setdefault(sign_in_id, asyncio.Lock())

    def _renew_in_background(self, sign_in: SignInSnap) -> None:
        task = self._background.get(sign_in.id)
        if task and not task.done():
            return

        async def run() -> None:
            async with self._lock(sign_in.id):
                cached = self._cache.get(sign_in.id)
                if cached and datetime.now(UTC) < cached.renew_from():
                    return
                with contextlib.suppress(SignInFailed):
                    await self._renew(sign_in, refused_generation=None)

        self._background[sign_in.id] = asyncio.create_task(run(), name=f"renew-{sign_in.name}")

    async def _allowed_hosts(self) -> dict[str, HostRule]:
        async with self.db.session() as session:
            rows = (await session.scalars(select(AllowedHost))).all()
        return {h.host: HostRule(h.host, h.kind, h.allow_http) for h in rows}

    async def _fetch(self, sign_in: SignInSnap) -> Fetched:
        """Every token fetch passes here, so renewals and failures are counted here."""
        try:
            fetched = await self._fetch_unmetered(sign_in)
        except FetchError:
            telemetry.token_fetched(sign_in.name, ok=False)
            raise
        telemetry.token_fetched(sign_in.name, ok=True)
        return fetched

    async def _fetch_unmetered(self, sign_in: SignInSnap) -> Fetched:
        settings = sign_in.settings
        url = str(settings.token_url)
        try:
            await check_url(url, self.hosts, local_setup=self.local_setup)
        except EgressDenied as denied:
            # ``hosts`` comes from the snapshot, which can lag a host an admin just
            # allowed (Test right after Add). The database decides before we refuse.
            try:
                await check_url(url, await self._allowed_hosts(), local_setup=self.local_setup)
            except EgressDenied as error:
                raise FetchError(f"the token URL is not allowed: {error}") from None
            except _DB_DOWN:
                raise FetchError(f"the token URL is not allowed: {denied}") from None
        self.fetches += 1
        return await fetch_token(settings, credential(settings, sign_in.values), resources(sign_in))

    def _remember(self, sign_in_id: uuid.UUID, token: Cached) -> Cached:
        """Keep a token in memory. Postgres answered or a fetch worked: no more local backoff."""
        self._cache[sign_in_id] = token
        self._retry.pop(sign_in_id, None)
        return token

    def _stand_in(self, sign_in: SignInSnap, refused_generation: int | None, error: str) -> Cached:
        """The old token while it may stand in (see ``_may_stand_in``), else the error."""
        old = self._cache.get(sign_in.id)
        if _may_stand_in(old, sign_in, refused_generation):
            return old
        raise SignInFailed(error)

    async def _renew(self, sign_in: SignInSnap, refused_generation: int | None) -> Cached:
        retry = self._retry.get(sign_in.id)
        if retry and datetime.now(UTC) < retry.at:
            # Postgres and the token service both failed just now. Waiting for
            # both time limits again on every call would only slow callers down.
            return self._stand_in(sign_in, refused_generation, retry.error)
        try:
            return await self._renew_locked(sign_in, refused_generation)
        except DBAPIError as error:
            code = getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None)
            if code == "55P03":  # lock_not_available: another copy is slow, not a DB outage
                raise SignInFailed("waited too long for another copy's renewal") from None
            if error.connection_invalidated or isinstance(error, OperationalError | InterfaceError):
                return await self._renew_in_memory(sign_in, refused_generation)
            raise
        except (OSError, TimeoutError, PoolTimeout):
            # No connection, or no answer at all. A lock wait ends with the
            # server's own error first (db/engine.py), so it never lands here.
            return await self._renew_in_memory(sign_in, refused_generation)

    async def _renew_in_memory(self, sign_in: SignInSnap, refused_generation: int | None) -> Cached:
        """Postgres is away: renew alone, unless a fetch would cancel other copies' tokens."""
        old = self._cache.get(sign_in.id)
        if (
            old
            and old.version == sign_in.version
            and old.generation != refused_generation
            and datetime.now(UTC) < old.renew_from()
        ):
            return old  # fetched a moment ago; only saving it to Postgres failed
        if sign_in.settings.new_token_cancels_old:
            return self._stand_in(
                sign_in,
                refused_generation,
                "waiting for the database: this token can only be renewed under the shared lock",
            )
        try:
            fetched = await self._fetch(sign_in)
        except FetchError as error:
            previous = self._retry.get(sign_in.id)
            failures = (previous.failures if previous else 0) + 1
            at = datetime.now(UTC) + _backoff(failures, error.refused)
            self._retry[sign_in.id] = _Retry(failures, at, str(error))
            return self._stand_in(sign_in, refused_generation, str(error))
        generation = (old.generation if old else 0) + 1
        return self._remember(
            sign_in.id,
            Cached(
                fetched.token, fetched.issued_at, fetched.expires_at, generation, sign_in.version
            ),
        )

    async def _renew_locked(self, sign_in: SignInSnap, refused_generation: int | None) -> Cached:
        """Renew under the row lock. A failure is committed first and raised after."""
        async with self.db.renewal_session() as session, session.begin():
            # Create the row first, so that parallel first fetches also queue on the lock.
            await session.execute(
                insert(SignInToken).values(sign_in_id=sign_in.id).on_conflict_do_nothing()
            )
            row = await session.scalar(
                select(SignInToken).where(SignInToken.sign_in_id == sign_in.id).with_for_update()
            )
            # The sign-in's version as it is now, worked out as the snapshot does.
            changed_at = await session.scalar(
                select(SignIn.updated_at).where(SignIn.id == sign_in.id)
            )
            current = changed_at.isoformat()
            if row.sign_in_version != current:
                # Written for another version of the sign-in: neither its token
                # nor its failures count.
                row.sign_in_version, row.token, row.failures = current, None, 0
                row.issued_at = row.expires_at = row.next_attempt_at = row.last_error = None
            now = datetime.now(UTC)
            stored = None
            if row.token and row.expires_at and row.issued_at:
                stored = Cached(
                    Secret(self.vault.decrypt(row.token).decode()),
                    row.issued_at,
                    row.expires_at,
                    row.generation,
                    sign_in.version,
                )
            if (
                stored
                and now < stored.usable_until()
                and row.generation != refused_generation
                and now < stored.renew_from()
            ):
                return self._remember(sign_in.id, stored)
            if sign_in.version != current:
                # This copy hasn't loaded the saved sign-in yet. It may use the
                # current token, but must not fetch with the old secret.
                failed = "The sign-in was just changed. This gateway copy loads it within seconds."
            elif row.next_attempt_at and now < row.next_attempt_at:
                failed = row.last_error or "the token service is failing"
            else:
                try:
                    fetched = await self._fetch(sign_in)
                except FetchError as error:
                    row.failures += 1
                    row.next_attempt_at = now + _backoff(row.failures, error.refused)
                    row.last_error = str(error)[:500]
                    row.updated_at = now
                    if error.refused and row.failures == REFUSED_LIMIT:
                        alert(
                            "sign_in_refused",
                            "A sign-in keeps being refused; trying every 15 minutes",
                            sign_in=sign_in.name,
                            error=row.last_error,
                        )
                        await enqueue(
                            session,
                            messages.sign_in_refused(sign_in.name, row.last_error),
                            subject=f"sign-in:{sign_in.id}",
                            repeat=self.notify_repeat,
                        )
                    failed = str(error)
                else:
                    if row.failures >= REFUSED_LIMIT:
                        await enqueue(
                            session,
                            messages.sign_in_works(sign_in.name),
                            subject=f"sign-in:{sign_in.id}",
                            repeat=self.notify_repeat,
                        )
                    row.token = self.vault.encrypt(fetched.token.reveal().encode())
                    row.issued_at, row.expires_at = fetched.issued_at, fetched.expires_at
                    row.generation += 1
                    row.failures, row.next_attempt_at, row.last_error = 0, None, None
                    row.updated_at = now
                    log.info(
                        "Renewed a token",
                        extra={
                            "sign_in": sign_in.name,
                            "expires_at": fetched.expires_at.isoformat(),
                        },
                    )
                    # Kept in memory before the commit: if the commit fails, the
                    # in-memory renewal uses this token instead of fetching again.
                    return self._remember(
                        sign_in.id,
                        Cached(
                            fetched.token,
                            fetched.issued_at,
                            fetched.expires_at,
                            row.generation,
                            sign_in.version,
                        ),
                    )
            if _may_stand_in(stored, sign_in, refused_generation):
                return self._remember(sign_in.id, stored)
        raise SignInFailed(failed)
