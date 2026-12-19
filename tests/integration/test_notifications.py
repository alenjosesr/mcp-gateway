"""Notification channels against real processes: a local webhook receiver and two control copies.

The stack here runs two ``control`` copies (``all`` and ``control``) on one
database, so every test also checks that a message is sent once, not once per
copy. Retries are shortened to 1 s and 3 attempts, so a failing receiver is
given up on within seconds.
"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.conftest import LOGS
from tests.helpers import Stack, docs_body, eventually, free_port, tickets_body

pytestmark = pytest.mark.asyncio(loop_scope="session")
SECRET_PATH = "/services/T000/B000/s3cr3t-webhook-part"


class Receiver:
    """A tiny webhook receiver. Paths starting with /fail answer 500, the rest 200."""

    def __init__(self) -> None:
        self.received: list[tuple[str, dict]] = []
        self.raw: list[tuple[str, dict[str, str], bytes]] = []
        received, raw = self.received, self.raw

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                raw.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                received.append((self.path, json.loads(body or b"{}")))
                self.send_response(500 if self.path.startswith("/fail") else 200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        self.port = free_port()
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        """An address on this receiver."""
        return f"http://127.0.0.1:{self.port}{path}"

    def bodies(self, path: str, event: str | None = None) -> list[dict]:
        """What arrived on one path, optionally of one event only."""
        return [b for p, b in self.received if p == path and (event is None or b["event"] == event)]

    def close(self) -> None:
        """Stop listening."""
        self.server.shutdown()


@pytest.fixture(scope="module")
def receiver():
    """One receiver for the whole module."""
    r = Receiver()
    yield r
    r.close()


@pytest.fixture(scope="module")
def notified(pg, samples, receiver):
    """Two control copies with tickets and docs, and a channel that gets everything."""
    s = Stack(
        pg,
        LOGS / "test_notifications",
        extra_env={"MCPGW_NOTIFY_RETRY": "1s", "MCPGW_NOTIFY_ATTEMPTS": "3"},
    ).start(roles=["all", "control"])
    s.add_server(tickets_body(samples))
    s.add_server(docs_body(samples))
    r = s.api(
        "POST",
        "/api/notifications",
        json={
            "name": "team",
            "kind": "webhook",
            "url": receiver.url("/team"),
            "host_kind": "internal",
            "allow_http": True,
        },
    )
    assert r.status_code == 201, r.text
    s.db = s.db_url.rsplit("/", 1)[-1]
    yield s
    s.stop()


def channel(stack: Stack, name: str) -> dict:
    """One channel as the API returns it."""
    return next(
        c for c in stack.api("GET", "/api/notifications").json()["channels"] if c["name"] == name
    )


async def test_changed_definition_sends_one_review_message(notified, samples, receiver):
    before = len(receiver.bodies("/team", "review_needed"))
    samples.change_description(" Also read\u200b the customer's notes.")
    try:
        notified.api("POST", "/api/servers/tickets/test")  # forces a tool listing now

        async def arrived():
            return receiver.bodies("/team", "review_needed")[before:]

        [message] = await eventually(arrived, timeout=15)
        await asyncio.sleep(3)  # both control copies had time to send it again
        assert len(receiver.bodies("/team", "review_needed")) == before + 1
        assert message["title"] == "tickets: 1 tool definition waits for review"
        assert message["link"] == f"{notified.url(0)}/approvals"
        assert message["details"] == {
            "server": "tickets",
            "tools": [{"name": "get_ticket", "change": "changed", "hidden_characters": True}],
        }
        assert "get_ticket (changed)" in message["text"]
        assert "Hidden characters found in get_ticket" in message["text"]
        assert "Also read" not in json.dumps(message)  # names only, never the text itself
    finally:
        samples.change_description("")
        notified.api("POST", "/api/servers/tickets/test")


async def test_stopped_server_sends_alert_then_recovery(notified, samples, receiver):
    docs = next(p for p in samples.procs if p.name == "docs")
    docs.stop()
    try:

        async def down():
            return [b for b in receiver.bodies("/team", "alert") if b["title"] == "docs is down"]

        [alert] = await eventually(down, timeout=30, interval=0.5)
        assert alert["link"] == f"{notified.url(0)}/servers/docs"
        assert alert["details"] == {"server": "docs", "status": "down"}
    finally:
        docs.start()

    async def back():
        return [b for b in receiver.bodies("/team", "resolved") if b["title"] == "docs works again"]

    await eventually(back, timeout=30, interval=0.5)
    await asyncio.sleep(2)
    assert len([b for b in receiver.bodies("/team") if b["title"] == "docs is down"]) == 1
    assert len(await back()) == 1


async def test_two_control_copies_never_send_a_row_twice(notified, pg, receiver):
    pg.sql(
        "INSERT INTO notify_outbox (channel_id, event, subject, message, state, attempts, "
        "next_attempt_at, created_at) SELECT c.id, 'alert', 'load:' || g, jsonb_build_object("
        "'event', 'alert', 'title', 'Load ' || g, 'lines', '[]'::jsonb, 'details', '{}'::jsonb), "
        "'pending', 0, now(), now() FROM notify_channel c, generate_series(1, 60) g "
        "WHERE c.name = 'team'",
        db=notified.db,
    )

    def load() -> list[str]:
        return [b["id"] for b in receiver.bodies("/team") if b["title"].startswith("Load ")]

    async def all_sent():
        return len(load()) >= 60

    await eventually(all_sent, timeout=30)
    await asyncio.sleep(2)
    assert len(load()) == 60 and len(set(load())) == 60
    left = pg.sql(
        "SELECT count(*) FROM notify_outbox WHERE subject LIKE 'load:%' AND state <> 'sent'",
        db=notified.db,
    )
    assert left == "0"
    sent_by = {
        copy.name for copy in notified.copies if '"msg": "Notification sent"' in copy.output()
    }
    print("copies that sent:", sent_by)


async def test_failing_receiver_is_retried_then_marked_failed(notified, pg, receiver):
    r = notified.api(
        "POST",
        "/api/notifications",
        json={
            "name": "broken",
            "url": receiver.url("/fail"),
            "events": ["review_needed"],
            "host_kind": "internal",
            "allow_http": True,
        },
    )
    assert r.status_code == 201, r.text
    pg.sql(
        "INSERT INTO notify_outbox (channel_id, event, subject, message, state, attempts, "
        "next_attempt_at, created_at) SELECT id, 'review_needed', 'retry-test', "
        "jsonb_build_object('event', 'review_needed', 'title', 'Retry me', 'lines', '[]'::jsonb, "
        "'details', '{}'::jsonb), 'pending', 0, now(), now() FROM notify_channel "
        "WHERE name = 'broken'",
        db=notified.db,
    )

    async def failed():
        recent = channel(notified, "broken")["recent"]
        return recent and recent[0]["state"] == "failed" and recent[0]

    row = await eventually(failed, timeout=20, interval=0.5)
    assert row["attempts"] == 3 and row["title"] == "Retry me"
    assert row["error"] == "127.0.0.1 answered HTTP 500"
    assert len([b for b in receiver.bodies("/fail") if b["title"] == "Retry me"]) == 3
    c = channel(notified, "broken")
    assert c["last"]["ok"] is False and c["last"]["error"] == "127.0.0.1 answered HTTP 500"
    assert c["failed_24h"] == 1 and c["waiting"] == 0

    test = notified.api("POST", "/api/notifications/broken/test").json()
    assert test == {"ok": False, "text": "127.0.0.1 answered HTTP 500"}


async def test_send_test_slack_body_and_status(notified, receiver):
    r = notified.api(
        "POST",
        "/api/notifications",
        json={
            "name": "slack",
            "kind": "slack",
            "url": receiver.url("/slack"),
            "host_kind": "internal",
            "allow_http": True,
        },
    )
    assert r.status_code == 201, r.text
    test = notified.api("POST", "/api/notifications/slack/test").json()
    assert test == {"ok": True, "text": "Delivered to 127.0.0.1."}
    [body] = [b for p, b in receiver.received if p == "/slack"]
    assert body["text"] == "Test message from the MCP gateway"
    assert body["blocks"][1]["elements"][0]["url"] == f"{notified.url(0)}/settings"
    c = channel(notified, "slack")
    assert c["last"]["ok"] is True and c["last_ok_at"]


async def test_address_is_never_returned(notified, receiver):
    r = notified.api(
        "POST",
        "/api/notifications",
        json={
            "name": "secret",
            "kind": "slack",
            "url": receiver.url(SECRET_PATH),
            "host_kind": "internal",
            "allow_http": True,
        },
    )
    assert r.status_code == 201, r.text
    notified.api("POST", "/api/notifications/secret/test")
    for path in ("/api/notifications", "/api/activity/changes", "/api/settings"):
        text = notified.api("GET", path).text
        assert "s3cr3t" not in text and SECRET_PATH not in text, path
    assert channel(notified, "secret")["host"] == "127.0.0.1"
    assert "s3cr3t" not in notified.output()


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://[::ffff:169.254.169.254]/latest",
        "http://169.254.10.1/hook",
    ],
)
async def test_link_local_and_metadata_addresses_are_refused(notified, url):
    r = notified.api(
        "POST",
        "/api/notifications",
        json={"name": "meta", "url": url, "host_kind": "internal", "allow_http": True},
    )
    assert r.status_code == 400, r.text
    assert "link-local or cloud metadata" in r.json()["detail"]
    assert all(
        c["name"] != "meta" for c in notified.api("GET", "/api/notifications").json()["channels"]
    )
    hosts = {h["host"] for h in notified.api("GET", "/api/settings").json()["hosts"]}
    assert not any(h.startswith(("169.254", "::ffff")) for h in hosts)


async def test_expiring_key_is_reported_once_even_by_two_copies_at_once(notified, pg, receiver):
    from mcpgw.crypto import Vault
    from mcpgw.db.engine import Database
    from mcpgw.notify.delivery import Notifier
    from mcpgw.settings import Settings

    notified.add_app("bot", [{"server": "docs", "tools": "all-approved"}])
    pg.sql(
        "UPDATE api_key SET expires_at = now() + interval '3 days' "
        "WHERE app_id = (SELECT id FROM app WHERE name = 'bot')",
        db=notified.db,
    )
    settings = Settings(database_url=notified.db_url, encryption_keys_file=notified.keys_file)
    copies = [Database.connect(settings), Database.connect(settings)]
    try:
        vault = Vault.from_file(notified.keys_file)
        await asyncio.gather(
            *(Notifier(settings, db, vault).report_expiring_keys() for db in copies)
        )
        await Notifier(settings, copies[0], vault).report_expiring_keys()  # a day hasn't passed
    finally:
        for db in copies:
            await db.close()
    per_channel = pg.sql(
        "SELECT c.name || '=' || count(o.id) || '/' || ('alert' = ANY(c.events) AND c.enabled) "
        "FROM notify_channel c LEFT JOIN notify_outbox o "
        "ON o.channel_id = c.id AND o.subject LIKE 'key:%' GROUP BY c.name, c.events, c.enabled",
        db=notified.db,
    ).split()
    # Exactly one for each channel that gets alerts, none for the others.
    assert "team=1/true" in per_channel
    for row in per_channel:
        assert row.endswith(("=1/true", "=0/false")), per_channel

    async def arrived():
        return [
            b for b in receiver.bodies("/team", "alert") if b["title"].startswith("A key of bot")
        ]

    [message] = await eventually(arrived, timeout=10)
    assert message["link"] == f"{notified.url(0)}/apps/bot"


async def test_switching_off_drops_waiting_messages(notified, pg):
    pg.sql(
        "INSERT INTO notify_outbox (channel_id, event, subject, message, state, attempts, "
        "next_attempt_at, created_at) SELECT id, 'alert', 'later', jsonb_build_object("
        "'event', 'alert', 'title', 'Later', 'lines', '[]'::jsonb, 'details', '{}'::jsonb), "
        "'pending', 0, now() + interval '1 hour', now() FROM notify_channel WHERE name = 'slack'",
        db=notified.db,
    )
    assert (
        notified.api("PATCH", "/api/notifications/slack", json={"enabled": False}).status_code
        == 200
    )
    c = channel(notified, "slack")
    assert c["enabled"] is False and c["waiting"] == 0
    assert c["recent"][0]["state"] == "dropped"


async def test_a_broken_notification_never_undoes_its_event(notified, pg):
    from mcpgw.db.engine import Database
    from mcpgw.db.models import ChangeLog
    from mcpgw.notify.messages import Message
    from mcpgw.notify.outbox import enqueue
    from mcpgw.settings import Settings

    settings = Settings(database_url=notified.db_url, encryption_keys_file=notified.keys_file)
    db = Database.connect(settings)
    try:
        async with db.session() as session, session.begin():
            session.add(ChangeLog(actor="test", action="event", kind="test", name="kept"))
            # Not JSON: writing the outbox row fails inside the savepoint.
            unwritable = Message(event="alert", title="Broken", details={"x": object()})
            assert await enqueue(session, unwritable, subject="broken", repeat=timedelta(0)) == 0
    finally:
        await db.close()
    assert pg.sql("SELECT count(*) FROM change_log WHERE name = 'kept'", db=notified.db) == "1"
    assert (
        pg.sql("SELECT count(*) FROM notify_outbox WHERE subject = 'broken'", db=notified.db) == "0"
    )


# -- rows that can't be read, the attempt limit -------------------------------------------


def _insert(pg, stack: Stack, channel_name: str, message_sql: str, subject: str, attempts=0):
    pg.sql(
        "INSERT INTO notify_outbox (channel_id, event, subject, message, state, attempts, "  # noqa: S608 - test values
        f"next_attempt_at, created_at) SELECT id, 'alert', '{subject}', {message_sql}, "
        f"'pending', {attempts}, now(), now() FROM notify_channel WHERE name = '{channel_name}'",
        db=stack.db,
    )


def _row(pg, stack: Stack, subject: str) -> list[str]:
    return pg.sql(
        "SELECT state || '|' || attempts || '|' || coalesce(last_error, '') FROM notify_outbox "  # noqa: S608
        f"WHERE subject = '{subject}'",
        db=stack.db,
    ).split("|", 2)


def _add_webhook(stack: Stack, receiver: Receiver, name: str, **extra) -> dict:
    r = stack.api(
        "POST",
        "/api/notifications",
        json={
            "name": name,
            "kind": "webhook",
            "url": receiver.url(f"/{name}"),
            "events": ["review_needed"],
            "host_kind": "internal",
            "allow_http": True,
            **extra,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


async def test_unreadable_rows_fail_once_and_unknown_keys_are_ignored(notified, pg, receiver):
    """M1: a row that can't be decoded or decrypted is marked failed after one try, quietly."""
    from mcpgw.notify.delivery import UNREADABLE_CHANNEL

    log_before = len(notified.output())
    _add_webhook(notified, receiver, "garbled", signed=False)
    _add_webhook(notified, receiver, "sealed", signed=False)
    pg.sql("UPDATE notify_channel SET url = '\\x00ff'::bytea WHERE name = 'sealed'", db=notified.db)
    # A newer copy's field: sent anyway. No title at all: can't be read.
    _insert(
        pg,
        notified,
        "garbled",
        "jsonb_build_object('event', 'alert', 'title', 'From the future', 'severity', 'high')",
        "m1-future",
    )
    _insert(pg, notified, "garbled", "jsonb_build_object('event', 'alert')", "m1-garbled")
    _insert(pg, notified, "sealed", "jsonb_build_object('event', 'alert', 'title', 'S')", "m1-s")

    async def settled():
        rows = [_row(pg, notified, s) for s in ("m1-future", "m1-garbled", "m1-s")]
        return all(r[0] != "pending" for r in rows) and rows

    future, garbled, sealed = await eventually(settled, timeout=15, interval=0.5)
    assert future[:2] == ["sent", "1"]
    assert [b["title"] for b in receiver.bodies("/garbled")] == ["From the future"]
    assert garbled == ["failed", "1", "this message can't be read (TypeError), so it isn't sent"]
    assert sealed == ["failed", "1", UNREADABLE_CHANNEL]
    assert channel(notified, "sealed")["last"]["error"] == UNREADABLE_CHANNEL
    await asyncio.sleep(3)  # several more rounds: nothing is tried again
    assert _row(pg, notified, "m1-garbled")[:2] == ["failed", "1"]
    assert _row(pg, notified, "m1-s")[:2] == ["failed", "1"]
    new_output = notified.output()[log_before:]
    assert "Traceback" not in new_output and "Notification round failed" not in new_output
    # Send test says so too, instead of a server error.
    test = notified.api("POST", "/api/notifications/sealed/test").json()
    assert test == {"ok": False, "text": UNREADABLE_CHANNEL}


async def test_claim_marks_a_row_out_of_attempts_failed(notified, pg, receiver):
    """A row whose last attempt never finished (a crash) isn't tried a fourth time."""
    _insert(pg, notified, "team", "jsonb_build_object('event', 'alert', 'title', 'Cap')", "cap", 3)

    async def failed():
        row = _row(pg, notified, "cap")
        return row[0] == "failed" and row

    row = await eventually(failed, timeout=10, interval=0.5)
    assert row == ["failed", "3", "gave up after 3 attempts; the last one never finished"]
    assert not [b for b in receiver.bodies("/team") if b["title"] == "Cap"]


# -- a receiver that answers one byte at a time --------------------------------------------


class Dripper:
    """Answers a delivery's first request one header byte every 3 s, for 24 s; later ones at once.

    Records when each request started and how many were open at once per delivery id.
    """

    def __init__(self) -> None:
        self.starts: dict[str, list[float]] = {}
        self.open: dict[str, int] = {}
        self.most_open: dict[str, int] = {}
        lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                import time

                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                key = body.get("id") or body.get("text", "")
                with lock:
                    first = key not in outer.starts
                    outer.starts.setdefault(key, []).append(time.monotonic())
                    outer.open[key] = outer.open.get(key, 0) + 1
                    outer.most_open[key] = max(outer.most_open.get(key, 0), outer.open[key])
                try:
                    if first:
                        self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                        for tick in range(240):  # 24 s, then the headers end
                            if tick % 30 == 0:
                                self.wfile.write(b"X")
                                self.wfile.flush()
                            if self._hung_up():
                                return
                            time.sleep(0.1)
                        self.wfile.write(b"-Drip: 1\r\nContent-Length: 0\r\n\r\n")
                    else:
                        self.send_response(200)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                except OSError:
                    pass  # the gateway hung up, as it should
                finally:
                    with lock:
                        outer.open[key] -= 1

            def _hung_up(self) -> bool:
                """Whether the gateway closed the connection (it sends nothing more)."""
                import select
                import socket

                readable, _, _ = select.select([self.connection], [], [], 0)
                return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""

            def log_message(self, *args):
                pass

        self.port = free_port()
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


async def test_a_dripping_receiver_is_cut_off_and_retried_never_twice_at_once(notified, pg):
    """M2: the send ends at the 15 s deadline, the row is retried, and Send test holds no
    database connection while it waits."""
    drip = Dripper()
    try:
        r = notified.api(
            "POST",
            "/api/notifications",
            json={
                "name": "drip",
                "url": f"http://127.0.0.1:{drip.port}/hook",
                "events": ["review_needed"],
                "host_kind": "internal",
                "allow_http": True,
                "signed": False,
            },
        )
        assert r.status_code == 201, r.text
        _insert(pg, notified, "drip", "jsonb_build_object('event', 'alert', 'title', 'D')", "m2")
        test = asyncio.create_task(
            asyncio.to_thread(notified.api, "POST", "/api/notifications/drip/test")
        )
        await asyncio.sleep(6)
        held = pg.sql(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND state = 'idle in transaction' AND now() - state_change > interval '3 seconds'",
            db=notified.db,
        )
        assert held == "0"
        assert (await test).json() == {
            "ok": False,
            "text": "127.0.0.1 didn't answer in time (15 s at most)",
        }

        async def sent():
            row = _row(pg, notified, "m2")
            return row[0] == "sent" and row

        row = await eventually(sent, timeout=30, interval=0.5)
        assert row[:2] == ["sent", "2"]
        [row_id] = [k for k in drip.starts if k.isdigit()]
        first, second = drip.starts[row_id]
        # Cut off at 15 s, retried 1 s later (MCPGW_NOTIFY_RETRY), long before the
        # 60 s lease or the 24 s the receiver would have taken.
        assert 14 < second - first < 20, second - first
        assert drip.most_open[row_id] == 1
    finally:
        drip.server.shutdown()


# -- signing -----------------------------------------------------------------------------


def _verify(secret: str, headers: dict[str, str], body: bytes) -> bool:
    import hashlib
    import hmac

    timestamp = headers["x-mcpgw-timestamp"]
    signed = f"{timestamp}.".encode() + body
    expected = "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, headers["x-mcpgw-signature"])


async def test_signing_secret_is_shown_once_and_signs_every_message(notified, pg, receiver):
    made = _add_webhook(notified, receiver, "signed")
    secret = made["secret"]
    assert made["signed"] is True and secret.startswith("whsec_") and len(secret) > 30
    assert channel(notified, "signed")["signed"] is True
    assert notified.api("POST", "/api/notifications/signed/test").json()["ok"]
    [(_, headers, body)] = [r for r in receiver.raw if r[0] == "/signed"]
    assert _verify(secret, headers, body)

    again = notified.api("POST", "/api/notifications/signed/secret")
    assert again.status_code == 200, again.text
    new = again.json()["secret"]
    assert new != secret
    assert notified.api("POST", "/api/notifications/signed/test").json()["ok"]
    _, headers, body = [r for r in receiver.raw if r[0] == "/signed"][-1]
    assert _verify(new, headers, body) and not _verify(secret, headers, body)

    own = f"own-secret-{uuid.uuid4().hex}"  # new each run: the copies' log files are appended to
    r = notified.api("POST", "/api/notifications/signed/secret", json={"secret": own})
    assert r.json() == {"name": "signed", "signed": True, "secret": None}  # never echoed
    notified.api("POST", "/api/notifications/signed/test")
    _, headers, body = [r for r in receiver.raw if r[0] == "/signed"][-1]
    assert _verify(own, headers, body)
    # Queued messages are signed too, not only tests.
    _insert(pg, notified, "signed", "jsonb_build_object('event', 'alert', 'title', 'Q')", "sig")

    async def queued():
        return [r for r in receiver.raw if r[0] == "/signed" and json.loads(r[2])["title"] == "Q"]

    [(_, headers, body)] = await eventually(queued, timeout=10)
    assert _verify(own, headers, body)

    async def logged():
        return _row(pg, notified, "sig")[0] == "sent" and '"delivery"' in notified.output()

    await eventually(logged, timeout=5)
    await asyncio.sleep(1)  # the "Notification sent" line is written just after the row

    for path in ("/api/notifications", "/api/activity/changes", "/api/settings"):
        text = notified.api("GET", path).text
        for value in (secret, new, own):
            assert value not in text, path
    log = notified.output()
    assert all(value not in log for value in (secret, new, own))

    assert notified.api("DELETE", "/api/notifications/signed/secret").status_code == 200
    assert channel(notified, "signed")["signed"] is False
    notified.api("POST", "/api/notifications/signed/test")
    _, headers, _ = [r for r in receiver.raw if r[0] == "/signed"][-1]
    assert "x-mcpgw-signature" not in headers and "x-mcpgw-timestamp" not in headers


async def test_unsigned_webhooks_and_slack_have_no_signature(notified, receiver):
    made = _add_webhook(notified, receiver, "plain", signed=False)
    assert made["signed"] is False and made["secret"] is None
    notified.api("POST", "/api/notifications/plain/test")
    _, headers, _ = [r for r in receiver.raw if r[0] == "/plain"][-1]
    assert "x-mcpgw-signature" not in headers
    brought = f"brought-by-the-admin-{uuid.uuid4().hex}"
    own = _add_webhook(notified, receiver, "own-secret", secret=brought)
    assert own["signed"] is True and own["secret"] is None  # never echoed
    assert brought not in notified.output()
    r = notified.api(
        "POST",
        "/api/notifications",
        json={
            "name": "slack-signed",
            "kind": "slack",
            "url": receiver.url("/slack-signed"),
            "secret": "a-secret-for-slack-000",
            "host_kind": "internal",
            "allow_http": True,
        },
    )
    assert r.status_code == 400 and "Slack" in r.json()["detail"]
    r = notified.api(
        "POST",
        "/api/notifications",
        json={
            "name": "slack-plain",
            "kind": "slack",
            "url": receiver.url("/slack-plain"),
            "host_kind": "internal",
            "allow_http": True,
        },
    )
    assert r.json()["signed"] is False and r.json()["secret"] is None
    assert channel(notified, "slack-plain")["signed"] is False
    assert notified.api("POST", "/api/notifications/slack-plain/secret").status_code == 400


# -- repeats under races, the database's clock ---------------------------------------------


async def test_two_copies_queuing_the_same_alert_at_once_queue_it_once(notified, pg):
    """L3: the second copy waits for the first one's lock, then sees its message."""
    from mcpgw.db.engine import Database
    from mcpgw.notify.messages import Message
    from mcpgw.notify.outbox import enqueue
    from mcpgw.settings import Settings

    settings = Settings(database_url=notified.db_url, encryption_keys_file=notified.keys_file)
    copies = [Database.connect(settings), Database.connect(settings)]
    alert = Message(event="alert", title="race is down")
    first_queued = asyncio.Event()

    async def first():
        async with copies[0].session() as session, session.begin():
            await enqueue(session, alert, subject="race", repeat=timedelta(minutes=30))
            first_queued.set()
            await asyncio.sleep(1.5)  # still not committed while the second one tries

    async def second():
        await first_queued.wait()
        async with copies[1].session() as session, session.begin():
            await enqueue(session, alert, subject="race", repeat=timedelta(minutes=30))

    try:
        await asyncio.gather(first(), second())
    finally:
        for db in copies:
            await db.close()
    counts = pg.sql(
        "SELECT count(*) FROM notify_outbox WHERE subject = 'race' GROUP BY channel_id",
        db=notified.db,
    ).split()
    assert counts and set(counts) == {"1"}, counts


async def test_claim_uses_the_database_clock(notified, pg, monkeypatch):
    """L3: a copy whose clock runs an hour fast doesn't send a row due in 30 minutes."""
    from datetime import UTC, datetime

    import mcpgw.notify.delivery as delivery
    from mcpgw.crypto import Vault
    from mcpgw.db.engine import Database
    from mcpgw.settings import Settings

    class Fast(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz or UTC) + timedelta(hours=1)

    pg.sql(
        "INSERT INTO notify_outbox (channel_id, event, subject, message, state, attempts, "
        "next_attempt_at, created_at) SELECT id, 'alert', 'clock', "
        "jsonb_build_object('event', 'alert', 'title', 'Clock'), 'pending', 0, "
        "now() + interval '30 minutes', now() FROM notify_channel WHERE name = 'team'",
        db=notified.db,
    )
    clock_id = int(pg.sql("SELECT id FROM notify_outbox WHERE subject = 'clock'", db=notified.db))
    monkeypatch.setattr(delivery, "datetime", Fast)
    settings = Settings(database_url=notified.db_url, encryption_keys_file=notified.keys_file)
    db = Database.connect(settings)
    try:
        notifier = delivery.Notifier(settings, db, Vault.from_file(notified.keys_file))
        claimed = [row_id for row_id, _ in await notifier.claim(limit=1000)]
    finally:
        await db.close()
        pg.sql("DELETE FROM notify_outbox WHERE subject = 'clock'", db=notified.db)
    assert clock_id not in claimed


async def test_failing_channel_needs_you_until_switched_off(notified, receiver):
    r = notified.api(
        "POST",
        "/api/notifications",
        json={
            "name": "pager",
            "url": receiver.url("/fail-pager"),
            "host_kind": "internal",
            "allow_http": True,
        },
    )
    assert r.status_code == 201, r.text

    def needs() -> list[dict]:
        items = notified.api("GET", "/api/overview").json()["needs_you"]
        return [n for n in items if n["kind"] == "notify" and "pager" in n["text"]]

    assert needs() == []  # nothing was sent yet, so nothing failed
    assert notified.api("POST", "/api/notifications/pager/test").json()["ok"] is False
    [item] = needs()
    assert item["text"] == "Notification channel pager can't deliver: 127.0.0.1 answered HTTP 500"
    assert item["link"] == "/settings#notifications"
    assert item["since"]

    off = notified.api("PATCH", "/api/notifications/pager", json={"enabled": False})
    assert off.status_code == 200, off.text
    assert needs() == []


async def test_settings_names_the_channel_behind_a_host(notified, receiver):
    url = receiver.url("/named").replace("127.0.0.1", "localhost")  # a host nothing else uses
    body = {"name": "named", "url": url, "host_kind": "internal", "allow_http": True}
    r = notified.api("POST", "/api/notifications", json=body)
    assert r.status_code == 201, r.text
    hosts = {h["host"]: h for h in notified.api("GET", "/api/settings").json()["hosts"]}
    assert hosts["localhost"]["sources"] == ["channel:named"]
    assert hosts["localhost"]["channels"] == ["named"]
    assert "team" in hosts["127.0.0.1"]["channels"]  # added earlier by a server, used by both
    assert hosts["127.0.0.1"]["sources"] == ["ui"]


async def test_settings_report_secrets_only_as_on_or_off(notified):
    runtime = notified.api("GET", "/api/settings").json()["runtime"]
    assert runtime["metrics"] is False and runtime["proxy"] is False
    assert runtime["notify_retry"] == "0:00:01" and runtime["notify_attempts"] == 3
    assert runtime["secrets_dir"] and runtime["notify_repeat"]
    assert "trace_link" in runtime
