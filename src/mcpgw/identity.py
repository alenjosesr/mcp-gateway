"""Who is calling: app keys, the local admin, UI sessions and the one-time admin link.

Why this exists: ADR section 10. App keys are shown once and stored as a hash.
The local admin has a scrypt password with limited attempts, and
``mcpgw admin-link`` always works as the way back in. Attempts are limited per
client address, so a stranger's wrong guesses never lock the admin out. UI logins last 8 hours,
are stored as hashes, and can be ended. Each session has a role (``admin`` or
``viewer``) and the method it came from: the local admin's password, or the
company login (``mcpgw.console_login``). The admin API never accepts anything
made for ``/mcp``: it reads the UI session cookie, and the few endpoints for
pipelines take an admin key (``mgwa_…``), which ``/mcp`` never accepts.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mcpgw.crypto import hash_password, new_token, token_hash, verify_password
from mcpgw.db.models import AdminUser, ApiKey, UiSession

APP_KEY_PREFIX = "mgw_"
#: Sessions are stored under an HMAC of the cookie with this label, not the
#: plain SHA-256 that 1.1 uses. 1.1 knows only admin sessions and treats every
#: row it finds as the admin, so it must never find a release 2 session (a
#: company viewer's would be admin there). See docs/upgrading.md.
SESSION_HASH_LABEL = b"mcpgw ui session v2"
#: Admin keys look different, so neither kind can pass for the other, even by mistake.
ADMIN_KEY_PREFIX = "mgwa_"
#: What an admin key may do. ``plan``: only show what ``apply`` would change
#: (``--dry-run``), for pull-request pipelines that run unreviewed code.
#: ``apply``: change its source's entries from files (and show the plan).
#: ``propose``: put tool definitions up for review before a rollout.
PERMISSIONS = ("plan", "apply", "propose")
SESSION_HOURS = 8
LINK_MINUTES = 15
MIN_PASSWORD = 12


class LoginError(Exception):
    """Login refused. The message is safe to show."""


def new_app_key() -> tuple[str, str, str]:
    """A new app key: (the key to show once, its hash, a short prefix to recognise it by)."""
    key = new_token(APP_KEY_PREFIX, 32)
    return key, token_hash(key), key[:10]


async def create_app_key(
    session: AsyncSession, app_id, *, name: str, days: int
) -> tuple[ApiKey, str]:
    """Store a new key for an app. Returns the row and the key, which is never stored."""
    key, digest, prefix = new_app_key()
    row = ApiKey(
        kind="app",
        app_id=app_id,
        name=name,
        prefix=prefix,
        hash=digest,
        expires_at=datetime.now(UTC) + timedelta(days=days),
    )
    session.add(row)
    return row, key


async def create_admin_key(
    session: AsyncSession,
    *,
    name: str,
    source: str,
    permissions: list[str],
    days: int,
    servers: list[str] | None = None,
) -> tuple[ApiKey, str]:
    """Store a new admin key for one source. Returns the row and the key, which is never stored."""
    key = new_token(ADMIN_KEY_PREFIX, 32)
    row = ApiKey(
        kind="admin",
        app_id=None,
        name=name,
        prefix=key[:11],
        hash=token_hash(key),
        expires_at=datetime.now(UTC) + timedelta(days=days),
        source=source,
        permissions=sorted(set(permissions)),
        servers=sorted(set(servers or [])),
    )
    session.add(row)
    return row, key


async def admin_key(session: AsyncSession, key: str) -> ApiKey | None:
    """The admin key row for a presented key, or ``None``. Expiry is the caller's check."""
    if not key.startswith(ADMIN_KEY_PREFIX):
        return None
    return await session.scalar(
        select(ApiKey).where(ApiKey.hash == token_hash(key), ApiKey.kind == "admin")
    )


async def admin(session: AsyncSession) -> AdminUser:
    """The local admin row, created on first use."""
    row = await session.get(AdminUser, 1, with_for_update=True)
    if row is None:
        row = AdminUser(id=1, username="admin")
        session.add(row)
        await session.flush()
    return row


async def new_admin_link(session: AsyncSession, ui_url: str) -> str:
    """A one-time link that sets the admin password. Works once, for 15 minutes."""
    row = await admin(session)
    token = new_token(nbytes=24)
    row.link_hash = token_hash(token)
    row.link_expires_at = datetime.now(UTC) + timedelta(minutes=LINK_MINUTES)
    return f"{ui_url}/setup#token={token}"


async def use_admin_link(session: AsyncSession, token: str, password: str) -> str:
    """Set the password with a one-time link. Returns the username."""
    if len(password) < MIN_PASSWORD:
        raise LoginError(f"The password needs at least {MIN_PASSWORD} characters.")
    row = await admin(session)
    now = datetime.now(UTC)
    if (
        not row.link_hash
        or row.link_hash != token_hash(token)
        or not row.link_expires_at
        or row.link_expires_at < now
    ):
        raise LoginError(
            "This link has expired or was already used. Run `mcpgw admin-link` for a new one."
        )
    row.password_hash = hash_password(password)
    row.link_hash = row.link_expires_at = None
    return row.username


class TooManyAttempts(LoginError):
    """This address must wait before it may try again."""

    def __init__(self, wait_s: float):
        self.wait_s = math.ceil(wait_s)
        super().__init__(
            f"Too many failed attempts from your address. Try again in {self.wait_s} seconds."
        )


@dataclass
class LoginThrottle:
    """Growing waits after failed logins, per client address, in memory.

    Why per address: one counter for the single admin let anyone keep the admin
    out with a few wrong guesses every few minutes. Here a wrong guess only
    slows down the address it came from, and the right password always works
    from any other address. The first ``free`` failures cost nothing (typos),
    then each failure doubles the wait, up to ``max_wait_s``. An address that
    stays quiet for ``forget_s`` starts over. The address is the direct peer, or
    what a proxy listed in ``FORWARDED_ALLOW_IPS`` says; uvicorn decides that.
    Kept in memory: each control copy counts on its own, which is enough to
    make guessing a 12-character password hopeless.
    """

    free: int = 3
    max_wait_s: float = 300.0
    forget_s: float = 900.0
    max_entries: int = 10_000
    clock: Callable[[], float] = time.monotonic
    _failures: dict[str, tuple[int, float]] = field(default_factory=dict)

    def wait_s(self, address: str) -> float:
        """Seconds this address must still wait before its next attempt; 0 if none."""
        failures, last = self._failures.get(address, (0, 0.0))
        now = self.clock()
        if failures and now - last > self.forget_s:
            del self._failures[address]
            return 0.0
        if failures <= self.free:
            return 0.0
        wait = min(2.0 ** (failures - self.free - 1), self.max_wait_s)
        return max(0.0, last + wait - now)

    def failed(self, address: str) -> None:
        """Count one failure from this address."""
        now = self.clock()
        if len(self._failures) >= self.max_entries:
            self._failures = {
                a: v for a, v in self._failures.items() if now - v[1] <= self.forget_s
            }
            if len(self._failures) >= self.max_entries:  # still full: forget the oldest half
                keep = sorted(self._failures.items(), key=lambda kv: kv[1][1])
                self._failures = dict(keep[len(keep) // 2 :])
        failures, last = self._failures.get(address, (0, now))
        if now - last > self.forget_s:
            failures = 0
        self._failures[address] = (failures + 1, now)

    def succeeded(self, address: str) -> None:
        """The right password: this address starts over."""
        self._failures.pop(address, None)

    def attempt(self, address: str) -> None:
        """Let one attempt through, counted as a failure until ``succeeded`` clears it.

        Counting before the slow password check matters: otherwise many attempts
        sent at once all pass ``wait_s`` before any failure is counted, and each
        gets a guess. Raises ``TooManyAttempts`` if the address must still wait.
        """
        if wait := self.wait_s(address):
            raise TooManyAttempts(wait)
        self.failed(address)


async def check_password(
    session: AsyncSession,
    username: str,
    password: str,
    *,
    throttle: LoginThrottle,
    address: str,
) -> str:
    """Check the admin password. Repeated failures make only this address wait."""
    throttle.attempt(address)  # before the first await, so attempts sent at once all count
    row = await admin(session)
    if row.password_hash is None:
        raise LoginError("No admin password is set yet. Run `mcpgw admin-link`.")
    # scrypt is slow on purpose; on the event loop it would stall every request.
    right = await asyncio.to_thread(verify_password, password, row.password_hash)
    if username != row.username or not right:
        raise LoginError("Wrong username or password.")  # already counted by attempt()
    throttle.succeeded(address)
    return row.username


def session_hash(token: str) -> str:
    """How a session cookie is stored: 64 hex characters, never what 1.1 looks up."""
    return hmac.new(SESSION_HASH_LABEL, token.encode(), hashlib.sha256).hexdigest()


def _session_hashes(token: str) -> tuple[str, str]:
    """This release's hash, and 1.1's for a session a 1.1 copy made (always the local admin)."""
    return session_hash(token), token_hash(token)


async def start_session(
    session: AsyncSession,
    username: str,
    *,
    role: str = "admin",
    method: str = "password",
    display_name: str | None = None,
    roles_digest: str | None = None,
) -> str:
    """Create a UI session; returns the cookie value. Only its hash is stored.

    The defaults are the local admin's. A company login passes the role it
    decided, its display name, and ``roles_digest`` (see ``UiSession``).
    """
    token = new_token(nbytes=32)
    session.add(
        UiSession(
            id_hash=session_hash(token),
            username=username,
            role=role,
            method=method,
            display_name=display_name,
            roles_digest=roles_digest,
            expires_at=datetime.now(UTC) + timedelta(hours=SESSION_HOURS),
        )
    )
    return token


async def session_row(session: AsyncSession, token: str | None) -> UiSession | None:
    """The live session behind a cookie, or ``None``."""
    if not token:
        return None
    row = await session.scalar(
        select(UiSession).where(UiSession.id_hash.in_(_session_hashes(token))).limit(1)
    )
    if row is None or row.expires_at < datetime.now(UTC):
        return None
    return row


async def end_session(session: AsyncSession, token: str | None) -> None:
    """Log out."""
    if token:
        await session.execute(
            delete(UiSession).where(UiSession.id_hash.in_(_session_hashes(token)))
        )


async def end_all_sessions(session: AsyncSession) -> None:
    """End every UI session, for example after a password change."""
    await session.execute(delete(UiSession))
