"""Token renewal against a real Postgres: stored failures, lock waits, sign-in versions.

The token service is replaced by a fake ``_fetch`` so each test controls how
long a fetch takes and whether it fails. Time limits are shortened (1 s per
request, 3 s for the token lock) so the lock tests take seconds, not minutes.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from mcpgw.crypto import Secret, Vault
from mcpgw.db import engine as engine_module
from mcpgw.db.engine import Database
from mcpgw.db.migrate import migrate
from mcpgw.db.models import NotifyChannel, NotifyOutbox, SignIn, SignInToken
from mcpgw.registry.snapshot import SignInSnap, _sign_in
from mcpgw.settings import Settings
from mcpgw.sign_in import store
from mcpgw.sign_in.renewal import REFUSED_RETRY, Cached, SignInFailed, TokenKeeper
from mcpgw.sign_in.service_token import Fetched, FetchError

pytestmark = pytest.mark.asyncio(loop_scope="session")

SETTINGS = {"token_url": "https://tokens.example/token", "client_id": "cid"}


@pytest.fixture(scope="module")
async def database(pg, tmp_path_factory):
    """One migrated database for this module, and its key file."""
    keys = tmp_path_factory.mktemp("renewal") / "keys"
    keys.write_text(Vault.new_key())
    settings = Settings(database_url=pg.new_database(), encryption_keys_file=keys)
    db = Database.connect(settings)
    await migrate(db)
    await db.close()
    return settings


@pytest.fixture
def short_limits(monkeypatch):
    """1 s per request and 3 s for the token lock, so waits are short."""
    monkeypatch.setattr(engine_module, "REQUEST_TIMEOUT_MS", 1_000)
    monkeypatch.setattr(engine_module, "LOCK_TIMEOUT_MS", 3_000)


@pytest.fixture
async def dbs(database, short_limits):
    """Two connection pools, as two gateway copies have."""
    pools = [Database.connect(database), Database.connect(database)]
    yield pools
    for db in pools:
        await db.close()


@pytest.fixture
def vault(database):
    return Vault.from_file(database.encryption_keys_file)


async def _new_sign_in(db: Database, vault: Vault) -> uuid.UUID:
    async with db.session() as session:
        row = await store.save(
            session,
            vault,
            row=None,
            name=f"t-{uuid.uuid4().hex[:8]}",
            kind="service_token",
            settings_in=SETTINGS,
            secrets={"client_secret": "secret"},
            used_by=[],
        )
        await session.commit()
        return row.id


async def _snap(db: Database, vault: Vault, sign_in_id: uuid.UUID) -> SignInSnap:
    """The sign-in as a gateway copy loads it, with its version."""
    async with db.session() as session:
        return _sign_in(await session.get(SignIn, sign_in_id), vault)


async def _token_row(db: Database, sign_in_id: uuid.UUID) -> SignInToken:
    async with db.session() as session:
        return await session.get(SignInToken, sign_in_id)


async def _change_version(db: Database, sign_in_id: uuid.UUID) -> None:
    """Change the sign-in's version without deleting its token row."""
    async with db.session() as session, session.begin():
        await session.execute(
            update(SignIn).where(SignIn.id == sign_in_id).values(updated_at=datetime.now(UTC))
        )


def _keeper(db: Database, vault: Vault, *, delay: float = 0.0, error: Exception | None = None):
    """A keeper whose token service answers after ``delay`` seconds, or fails with ``error``."""
    keeper = TokenKeeper(db, vault, resource=None)

    async def fetch(_: SignInSnap) -> Fetched:
        keeper.fetches += 1
        await asyncio.sleep(delay)
        if error is not None:
            raise error
        now = datetime.now(UTC)
        return Fetched(Secret(f"token-{uuid.uuid4().hex[:8]}"), now, now + timedelta(minutes=10))

    keeper._fetch = fetch
    return keeper


async def test_failures_are_stored_so_copies_back_off(dbs, vault):
    """The failure count used to be rolled back, so backoff and the 15-minute wait never held."""
    sign_in_id = await _new_sign_in(dbs[0], vault)
    snap = await _snap(dbs[0], vault, sign_in_id)
    keeper = _keeper(dbs[0], vault, error=FetchError("unknown client", refused=True))

    with pytest.raises(SignInFailed, match="unknown client"):
        await keeper.get(snap)
    row = await _token_row(dbs[0], sign_in_id)
    assert row.failures == 1 and row.last_error == "unknown client"
    assert row.next_attempt_at > datetime.now(UTC)

    # The other copy honours the stored backoff and doesn't fetch.
    other = _keeper(dbs[1], vault)
    with pytest.raises(SignInFailed, match="unknown client"):
        await other.get(snap)
    assert other.fetches == 0

    # After three refusals the next attempt is 15 minutes away.
    for _ in range(2):
        async with dbs[0].session() as session, session.begin():
            await session.execute(
                update(SignInToken)
                .where(SignInToken.sign_in_id == sign_in_id)
                .values(next_attempt_at=None)
            )
        with pytest.raises(SignInFailed):
            await keeper.get(snap)
    row = await _token_row(dbs[0], sign_in_id)
    assert row.failures == 3
    assert row.next_attempt_at > datetime.now(UTC) + REFUSED_RETRY - timedelta(minutes=1)


async def test_refused_sign_in_notifies_once_and_its_recovery_too(dbs, vault):
    """The third refusal queues an alert in the renewal's transaction; a new token, a recovery."""
    async with dbs[0].session() as session, session.begin():
        session.add(
            NotifyChannel(
                name=f"ops-{uuid.uuid4().hex[:6]}",
                kind="webhook",
                url=vault.encrypt(b"https://hooks.example/x"),
                host="hooks.example",
                events=["alert"],
                enabled=True,
            )
        )
    sign_in_id = await _new_sign_in(dbs[0], vault)
    snap = await _snap(dbs[0], vault, sign_in_id)
    refusing = _keeper(dbs[0], vault, error=FetchError("unknown client", refused=True))

    async def queued() -> list[tuple[str, str]]:
        async with dbs[0].session() as session:
            rows = await session.scalars(
                select(NotifyOutbox)
                .where(NotifyOutbox.subject == f"sign-in:{sign_in_id}")
                .order_by(NotifyOutbox.id)
            )
            return [(r.event, r.message["title"]) for r in rows]

    async def allow_retry() -> None:
        async with dbs[0].session() as session, session.begin():
            await session.execute(
                update(SignInToken)
                .where(SignInToken.sign_in_id == sign_in_id)
                .values(next_attempt_at=None)
            )

    for attempt in range(4):
        with pytest.raises(SignInFailed):
            await refusing.get(snap)
        if attempt == 1:
            assert await queued() == []  # two refusals are not an alert yet
        await allow_retry()
    title = f"Sign-in {snap.name} keeps being refused"
    assert await queued() == [("alert", title)]  # the fourth refusal doesn't repeat it

    await _keeper(dbs[0], vault).get(snap)
    assert await queued() == [("alert", title), ("resolved", f"Sign-in {snap.name} works again")]


async def test_waiting_for_another_copys_renewal_is_not_an_outage(dbs, vault):
    """The wait outlasts one request's limit; the second copy still uses the first copy's token."""
    sign_in_id = await _new_sign_in(dbs[0], vault)
    snap = await _snap(dbs[0], vault, sign_in_id)
    slow, waiting = _keeper(dbs[0], vault, delay=2.5), _keeper(dbs[1], vault)

    first = asyncio.create_task(slow.get(snap))
    await asyncio.sleep(0.3)  # the slow copy now holds the lock
    second = await waiting.get(snap)

    assert (await first).token == second.token
    assert (slow.fetches, waiting.fetches) == (1, 0)


async def test_waiting_too_long_fails_without_fetching(dbs, vault):
    """Past the lock limit the caller gets a clear error, never a renewal without the lock."""
    sign_in_id = await _new_sign_in(dbs[0], vault)
    snap = await _snap(dbs[0], vault, sign_in_id)
    slow, waiting = _keeper(dbs[0], vault, delay=4.0), _keeper(dbs[1], vault)

    first = asyncio.create_task(slow.get(snap))
    await asyncio.sleep(0.3)
    with pytest.raises(SignInFailed, match="waited too long"):
        await waiting.get(snap)
    assert waiting.fetches == 0
    await first


async def test_token_for_an_older_sign_in_version_is_not_adopted(dbs, vault):
    """A token fetched with the old settings is never used for the new ones."""
    sign_in_id = await _new_sign_in(dbs[0], vault)
    old_snap = await _snap(dbs[0], vault, sign_in_id)
    stale = _keeper(dbs[0], vault)
    old_token = await stale.get(old_snap)

    # The sign-in changes, but its token row stays (as in a race with a renewal).
    await _change_version(dbs[0], sign_in_id)
    new_snap = await _snap(dbs[0], vault, sign_in_id)
    fresh = _keeper(dbs[1], vault)
    new_token = await fresh.get(new_snap)
    assert new_token.token != old_token.token and fresh.fetches == 1
    assert (await _token_row(dbs[0], sign_in_id)).sign_in_version == new_snap.version

    # A copy that hasn't loaded the change yet uses the current token, without fetching.
    stale.forget(sign_in_id)
    assert (await stale.get(old_snap)).token == new_token.token
    assert stale.fetches == 1


async def test_copy_with_old_settings_does_not_fetch(dbs, vault):
    """After a save, a copy that hasn't reloaded can't store a token fetched with the old secret."""
    sign_in_id = await _new_sign_in(dbs[0], vault)
    old_snap = await _snap(dbs[0], vault, sign_in_id)
    await _change_version(dbs[0], sign_in_id)

    stale = _keeper(dbs[0], vault)
    with pytest.raises(SignInFailed, match="just changed"):
        await stale.get(old_snap)
    assert stale.fetches == 0


async def test_forget_stops_a_background_renewal(dbs, vault):
    """After a save, the new settings don't wait behind a renewal started with the old ones."""
    sign_in_id = await _new_sign_in(dbs[0], vault)
    old_snap = await _snap(dbs[0], vault, sign_in_id)
    keeper = _keeper(dbs[0], vault, delay=60)
    now = datetime.now(UTC)
    old = Cached(
        Secret("old"), now - timedelta(minutes=9), now + timedelta(minutes=1), 0, old_snap.version
    )
    keeper._remember(sign_in_id, old)
    await keeper.get(old_snap)  # in the last 20% of its life: renews in the background
    await asyncio.sleep(0.3)
    task = keeper._background[sign_in_id]

    await _change_version(dbs[0], sign_in_id)
    keeper.forget(sign_in_id)
    new_snap = await _snap(dbs[0], vault, sign_in_id)
    keeper._fetch = _keeper(dbs[0], vault)._fetch
    token = await asyncio.wait_for(keeper.get(new_snap), timeout=3)

    assert task.cancelled() and token.version == new_snap.version


async def test_save_during_a_renewal_says_what_happened(dbs, vault):
    """An admin save that waits for a renewal's row lock gets a readable message, not a 500."""
    sign_in_id = await _new_sign_in(dbs[0], vault)
    snap = await _snap(dbs[0], vault, sign_in_id)
    token = await _keeper(dbs[1], vault).get(snap)  # the token row exists now
    slow = _keeper(dbs[1], vault, delay=2.5)
    renewing = asyncio.create_task(slow.renew_after_refusal(snap, token))
    await asyncio.sleep(0.3)  # the renewal now holds the row lock

    async with dbs[0].session() as session:
        row = await session.scalar(select(SignIn).where(SignIn.id == sign_in_id))
        with pytest.raises(store.SignInProblem, match="being renewed"):
            await store.save(
                session,
                vault,
                row=row,
                name=row.name,
                kind=row.type,
                settings_in=SETTINGS,
                secrets=None,
                used_by=[],
            )
    await renewing


async def test_a_host_allowed_after_the_last_snapshot_is_read_from_the_database(
    dbs, vault, monkeypatch
):
    """Test right after Add: the token host is in the database, not yet in the snapshot.

    A snapshot read that started before the server was saved can finish after the
    checker set ``keeper.hosts``, and put back a list without the new host. The
    keeper asks the database before refusing, so that race never fails a sign-in.
    """
    from mcpgw.db.models import AllowedHost
    from mcpgw.egress import EgressDenied
    from mcpgw.sign_in import renewal

    async def check_url(url, hosts, *, local_setup):
        if "tokens.example" not in hosts:
            raise EgressDenied("tokens.example is not an allowed host.")

    async def fetch_token(settings, secret, resource):
        now = datetime.now(UTC)
        return Fetched(Secret("fresh"), now, now + timedelta(minutes=10))

    monkeypatch.setattr(renewal, "check_url", check_url)
    monkeypatch.setattr(renewal, "fetch_token", fetch_token)
    db = dbs[0]
    keeper = TokenKeeper(db, vault, resource=None)
    snap = await _snap(db, vault, await _new_sign_in(db, vault))

    with pytest.raises(FetchError, match="not an allowed host"):
        await keeper._fetch(snap)

    async with db.session() as session, session.begin():
        session.add(AllowedHost(host="tokens.example", kind="public", sources=[]))
    keeper.hosts = {}  # the stale snapshot
    fetched = await keeper._fetch(snap)
    assert fetched.token.reveal() == "fresh"
