"""``/mcp`` accepts app keys or company tokens, and never mixes the two (ADR section 10)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from mcpgw.crypto import token_hash
from mcpgw.gateway import calllog
from mcpgw.gateway.caller import who
from mcpgw.gateway.calllog import CallLogWriter, person_label
from mcpgw.gateway.server import CallerVerifier
from mcpgw.oidc import Caller
from mcpgw.registry.snapshot import AppSnap, KeySnap, Snapshot

ISS = "https://sso.example.com/realms/acme"
APP = AppSnap(uuid.uuid4(), "support-assistant", 60, ())
KEY = "mgw_" + "k" * 40
JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln"


class FakeOidc:
    def __init__(self, caller: Caller | None):
        self.caller = caller
        self.seen: list[str] = []

    async def verify(self, token: str) -> Caller | None:
        self.seen.append(token)
        return self.caller


class FakeLog:
    def __init__(self):
        self.clients: list[tuple[str, str, bool]] = []
        self.keys: list[uuid.UUID] = []

    def client_seen(self, issuer, client_id, *, known):
        self.clients.append((issuer, client_id, known))

    def key_used(self, key_id, app_id):
        self.keys.append(key_id)


def _state(oidc, *, clients=None, keys=None):
    snapshot = Snapshot(
        datetime.now(UTC),
        apps={APP.id: APP},
        keys=keys or {},
        clients=clients if clients is not None else {(ISS, "support-assistant"): APP.id},
    )
    return SimpleNamespace(holder=SimpleNamespace(current=snapshot), calllog=FakeLog(), oidc=oidc)


def _caller(client_id="support-assistant", person="ada", groups=("leads",)):
    return Caller(ISS, client_id, person, frozenset(groups), 2_000_000_000)


async def test_company_token_names_app_person_and_groups():
    state = _state(FakeOidc(_caller()))
    token = await CallerVerifier(state).verify_token(JWT)
    caller = who(token)
    assert (caller.app_id, caller.person, caller.groups) == (APP.id, "ada", {"leads"})
    assert token.client_id == APP.name and token.token == "jwt-***"
    assert state.calllog.clients == [(ISS, "support-assistant", True)]


async def test_token_without_person_has_no_groups():
    token = await CallerVerifier(_state(FakeOidc(_caller(person=None, groups=())))).verify_token(
        JWT
    )
    assert who(token).groups is None  # so a rule with groups can never match


async def test_unknown_client_is_refused_and_noted():
    state = _state(FakeOidc(_caller(client_id="unknown-bot")))
    assert await CallerVerifier(state).verify_token(JWT) is None
    assert state.calllog.clients == [(ISS, "unknown-bot", False)]


async def test_client_of_another_issuer_is_unknown():
    caller = Caller("https://other.example.com", "support-assistant", None, frozenset(), 0)
    assert await CallerVerifier(_state(FakeOidc(caller))).verify_token(JWT) is None


async def test_app_key_never_goes_to_the_token_check():
    oidc = FakeOidc(_caller())
    keys = {token_hash(KEY): KeySnap(uuid.uuid4(), APP.id, datetime.now(UTC) + timedelta(days=1))}
    state = _state(oidc, keys=keys)
    assert who(await CallerVerifier(state).verify_token(KEY)).app_id == APP.id
    assert await CallerVerifier(state).verify_token("mgw_not-a-key") is None
    assert oidc.seen == []  # a key is only ever looked up as a key


async def test_token_is_never_looked_up_as_a_key():
    # Even if a token's hash were stored as a key, it is not a key: it lacks the prefix.
    keys = {token_hash(JWT): KeySnap(uuid.uuid4(), APP.id, datetime.now(UTC) + timedelta(days=1))}
    assert await CallerVerifier(_state(None, keys=keys)).verify_token(JWT) is None
    oidc = FakeOidc(None)
    assert await CallerVerifier(_state(oidc, keys=keys)).verify_token(JWT) is None
    assert oidc.seen == [JWT]


async def test_without_company_login_only_keys_work():
    assert await CallerVerifier(_state(None)).verify_token(JWT) is None


# -- the call log -----------------------------------------------------------------------------


def test_person_label_modes():
    assert person_label("ada", "id") == "ada"
    assert person_label("ada", "none") is None
    assert person_label(None, "hash", b"k") is None
    hashed = person_label("ada@example.com", "hash", b"key-1")
    assert len(hashed) == 24 and "ada" not in hashed
    assert hashed == person_label("ada@example.com", "hash", b"key-1")  # same on every copy
    assert hashed != person_label("ada@example.com", "hash", b"key-2")  # keyed: no dictionary


def test_writer_labels_people_before_logging():
    writer = CallLogWriter(SimpleNamespace(), people="hash", people_key=b"k")
    record = calllog.CallRecord(
        datetime.now(UTC), uuid.uuid4(), "a", "s", "t", "ok", None, 1.0, "gw1", None, "ada"
    )
    writer.write(record)
    assert writer.waiting[-1].person == person_label("ada", "hash", b"k")


def test_unknown_clients_are_bounded_and_logged_rarely(caplog):
    writer = CallLogWriter(SimpleNamespace())
    for i in range(calllog.MAX_CLIENTS_WAITING + 50):
        writer.client_seen(ISS, f"bot-{i}", known=False)
    assert len(writer._clients) == calllog.MAX_CLIENTS_WAITING
    caplog.clear()
    caplog.set_level("WARNING", logger="mcpgw.call")
    for _ in range(10):
        writer.client_seen(ISS, "new-bot", known=False)
        writer.client_seen(ISS, "known", known=True)
    refused = [r for r in caplog.records if "no app has its client ID" in r.getMessage()]
    assert len(refused) == 1  # once per UNKNOWN_LOG_S, not once per call


@pytest.mark.parametrize("known", [True, False])
def test_clients_are_noted_known_or_not(known):
    writer = CallLogWriter(SimpleNamespace())
    writer.client_seen(ISS, "x", known=known)
    assert writer._clients == {(ISS, "x")}


async def test_rows_that_dont_fit_back_after_a_failed_flush_count_as_dropped():
    """#48: rows the database never got and that no longer fit are counted in ``dropped``."""
    writer = CallLogWriter(SimpleNamespace())
    for n in range(10):
        writer.write(
            calllog.CallRecord(
                datetime.now(UTC), uuid.uuid4(), "a", "s", f"t{n}", "ok", None, 1.0, "gw1", None
            )
        )

    async def outage(batch, keys):
        # Newer calls fill the queue while Postgres is away.
        writer.waiting.extend([batch[0]] * (calllog.MAX_WAITING - 4))
        raise OperationalError("INSERT", None, ConnectionError("gone"))

    writer._write = outage
    with pytest.raises(OperationalError):
        await writer.flush()
    assert len(writer.waiting) == calllog.MAX_WAITING
    assert writer.dropped == 6  # 4 of the 10 fit back in front
    assert [r.tool for r in list(writer.waiting)[:4]] == ["t6", "t7", "t8", "t9"]
