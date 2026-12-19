"""Notification channels: add, change, test and delete them; see how delivery went.

Why this exists: admins should hear about tools waiting for review and about
alerts without keeping the console open (ADR sections 12 and 15). A channel is
a generic webhook or a Slack incoming webhook.

The address is stored encrypted and never returned: a Slack webhook URL alone
lets anyone post to the channel. The API and the UI show only its host.

Saving a channel allows its host the same way saving a server does, with the
kind (public or internal) and plain-HTTP choice the admin made, and it is
checked against the egress rules right away (link-local and metadata
addresses are refused, a public host must resolve to public addresses). Every
send is checked again, because DNS answers change.

A webhook channel can sign its messages (``X-MCPGW-Signature``). The secret is
made when the channel is saved, unless the admin brings their own or turns
signing off, and is returned once, in that answer or when it is made again,
like an app key. After that only "signed" is shown.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update

from mcpgw.api.deps import Editor, Session, State, Viewer
from mcpgw.db.models import AllowedHost, NotifyChannel, NotifyOutbox
from mcpgw.egress import LOCAL_HOST_NAMES, EgressDenied, HostRule, check_url, host_of
from mcpgw.names import check_name
from mcpgw.notify import messages
from mcpgw.notify.delivery import allowed_hosts, send_now
from mcpgw.registry.changes import record

router = APIRouter(prefix="/api/notifications", tags=["notifications"])
Event = Literal["review_needed", "alert"]
RECENT = 10
SECRET_PREFIX = "whsec_"  # noqa: S105 - a label in front of the random part


def _address(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value.startswith(("http://", "https://")) or not host_of(value):
        raise ValueError("enter the full webhook address, such as https://hooks.slack.com/…")
    return value


class ChannelIn(BaseModel):
    """A new channel. ``url`` is never returned once saved."""

    name: str
    kind: Literal["webhook", "slack"] = "webhook"
    url: str
    events: list[Event] = Field(default_factory=lambda: ["review_needed", "alert"], min_length=1)
    enabled: bool = True
    host_kind: Literal["internal", "public"] = "public"
    allow_http: bool = False
    signed: bool = Field(
        default=True, description="Webhook only: sign each message (X-MCPGW-Signature)"
    )
    secret: str | None = Field(
        default=None,
        min_length=16,
        max_length=200,
        description="Webhook only: sign with this secret instead of one the gateway makes",
    )

    _name = field_validator("name")(classmethod(lambda cls, v: check_name("Channel", v)))
    _url = field_validator("url")(classmethod(lambda cls, v: _address(v)))


class ChannelPatch(BaseModel):
    """Changes to a channel. Only the fields that are sent change."""

    events: list[Event] | None = Field(default=None, min_length=1)
    enabled: bool | None = None
    url: str | None = Field(default=None, description="A new address replaces the old one")
    host_kind: Literal["internal", "public"] = "public"
    allow_http: bool = False

    _url = field_validator("url")(classmethod(lambda cls, v: _address(v)))


class SecretIn(BaseModel):
    """A new signing secret: your own, or leave it out to have one made."""

    secret: str | None = Field(default=None, min_length=16, max_length=200)


class TestResult(BaseModel):
    """The outcome of "Send test"."""

    ok: bool
    text: str


async def _get(session, name: str) -> NotifyChannel:
    row = await session.scalar(select(NotifyChannel).where(NotifyChannel.name == name))
    if row is None:
        raise HTTPException(404, f"No notification channel is called {name}.")
    return row


async def _check_and_allow(
    session, state, url: str, kind: str, allow_http: bool, channel: str
) -> str:
    """Refuse an address the gateway may not reach; otherwise allow its host. Returns the host.

    The check runs against the host rule as it will be after saving, so a
    refusal leaves nothing behind (the caller doesn't commit). A new host
    records the channel that added it, so Settings can say where it came from.
    """
    host = host_of(url)
    local = state.settings.local_setup
    hosts = await allowed_hosts(session)
    row = await session.get(AllowedHost, host)
    if row is None:
        rule = HostRule(host, kind, allow_http or (local and host in LOCAL_HOST_NAMES))
        session.add(
            AllowedHost(
                host=host,
                kind=rule.kind,
                allow_http=rule.allow_http,
                sources=[f"channel:{channel}"],
            )
        )
    else:
        rule = HostRule(host, row.kind, row.allow_http or allow_http)
        row.allow_http = rule.allow_http
    try:
        await check_url(url, {**hosts, host: rule}, local_setup=local)
    except EgressDenied as denied:
        raise HTTPException(400, f"The gateway may not send to this address: {denied}") from None
    return host


def _public(row: NotifyChannel, counts: dict, recent: list[NotifyOutbox]) -> dict:
    """A channel as the UI sees it: never the address, only its host."""
    return {
        "name": row.name,
        "kind": row.kind,
        "host": row.host,
        "signed": row.secret is not None,
        "events": row.events,
        "enabled": row.enabled,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "last": None
        if row.last_attempt_at is None
        else {"at": row.last_attempt_at, "ok": row.last_ok, "error": row.last_error},
        "last_ok_at": row.last_ok_at,
        "waiting": counts.get("pending", 0),
        "sent_24h": counts.get("sent", 0),
        "failed_24h": counts.get("failed", 0),
        "recent": [
            {
                "id": m.id,
                "event": m.event,
                "title": (m.message or {}).get("title", ""),
                "state": m.state,
                "attempts": m.attempts,
                "created_at": m.created_at,
                "sent_at": m.sent_at,
                "next_attempt_at": m.next_attempt_at if m.state == "pending" else None,
                "error": m.last_error,
            }
            for m in recent
        ],
    }


@router.get("")
async def list_channels(session: Session, _: Viewer) -> dict:
    """Every channel with its latest delivery, counts for the last day, and recent messages."""
    rows = (await session.scalars(select(NotifyChannel).order_by(NotifyChannel.name))).all()
    since = datetime.now(UTC) - timedelta(days=1)
    counts: dict = {}
    for channel_id, state, n in (
        await session.execute(
            select(NotifyOutbox.channel_id, NotifyOutbox.state, func.count())
            .where((NotifyOutbox.state == "pending") | (NotifyOutbox.created_at > since))
            .group_by(NotifyOutbox.channel_id, NotifyOutbox.state)
        )
    ).all():
        counts.setdefault(channel_id, {})[state] = n
    recent = (
        select(
            NotifyOutbox,
            func.row_number()
            .over(partition_by=NotifyOutbox.channel_id, order_by=NotifyOutbox.id.desc())
            .label("n"),
        )
    ).subquery()
    latest: dict = {}
    for message in (
        await session.scalars(
            select(NotifyOutbox)
            .join(recent, recent.c.id == NotifyOutbox.id)
            .where(recent.c.n <= RECENT)
            .order_by(NotifyOutbox.id.desc())
        )
    ).all():
        latest.setdefault(message.channel_id, []).append(message)
    return {
        "events": [{"id": k, "label": v} for k, v in messages.EVENTS.items()],
        "channels": [_public(r, counts.get(r.id, {}), latest.get(r.id, [])) for r in rows],
    }


@router.post("", status_code=201)
async def add_channel(body: ChannelIn, session: Session, state: State, user: Editor) -> dict:
    """Save a channel. Its host becomes an allowed host, after the egress check."""
    if await session.scalar(select(NotifyChannel).where(NotifyChannel.name == body.name)):
        raise HTTPException(409, f"A channel called {body.name} already exists.")
    if body.kind == "slack" and body.secret:
        raise HTTPException(400, "Slack channels aren't signed: Slack checks its own addresses.")
    host = await _check_and_allow(
        session, state, body.url, body.host_kind, body.allow_http, body.name
    )
    made = None
    if body.kind == "webhook" and not body.secret and body.signed:
        made = _new_secret()
    secret = body.secret if body.kind == "webhook" else None
    secret = secret or made
    session.add(
        NotifyChannel(
            name=body.name,
            kind=body.kind,
            url=state.vault.encrypt(body.url.encode()),
            secret=state.vault.encrypt(secret.encode()) if secret else None,
            host=host,
            events=list(dict.fromkeys(body.events)),
            enabled=body.enabled,
        )
    )
    await record(
        session,
        actor=user.name,
        action="create",
        kind="channel",
        name=body.name,
        after={
            "kind": body.kind,
            "host": host,
            "events": body.events,
            "enabled": body.enabled,
            "signed": secret is not None,
        },
    )
    await session.commit()
    # A secret the gateway made is shown this once; one the admin brought isn't echoed.
    return {"name": body.name, "host": host, "signed": secret is not None, "secret": made}


def _new_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(32)


@router.patch("/{name}")
async def change_channel(
    name: str, body: ChannelPatch, session: Session, state: State, user: Editor
) -> dict:
    """Change which events a channel gets, switch it on or off, or give it a new address."""
    row = await _get(session, name)
    after: dict = {}
    if body.events is not None:
        row.events = after["events"] = list(dict.fromkeys(body.events))
    if body.url is not None:
        row.host = after["host"] = await _check_and_allow(
            session, state, body.url, body.host_kind, body.allow_http, name
        )
        row.url = state.vault.encrypt(body.url.encode())
        row.last_attempt_at = row.last_ok = row.last_ok_at = row.last_error = None
    if body.enabled is not None:
        row.enabled = after["enabled"] = body.enabled
        if not body.enabled:
            # Messages still waiting would arrive in a burst when it is switched back on.
            await session.execute(
                update(NotifyOutbox)
                .where(NotifyOutbox.channel_id == row.id, NotifyOutbox.state == "pending")
                .values(state="dropped", last_error="the channel was switched off")
            )
    row.updated_at = datetime.now(UTC)
    await record(session, actor=user.name, action="change", kind="channel", name=name, after=after)
    await session.commit()
    return {"ok": True}


@router.delete("/{name}")
async def delete_channel(name: str, session: Session, user: Editor) -> dict:
    """Delete a channel and its queued messages. Its host stays allowed."""
    row = await _get(session, name)
    await session.delete(row)
    await record(session, actor=user.name, action="delete", kind="channel", name=name)
    await session.commit()
    return {"ok": True}


@router.post("/{name}/secret")
async def new_secret(
    name: str, session: Session, state: State, user: Editor, body: SecretIn | None = None
) -> dict:
    """Sign a webhook channel's messages with a new secret. The old one stops working at once.

    Returns the secret the gateway made, this once (``None`` if you sent your own).
    """
    row = await _get(session, name)
    if row.kind != "webhook":
        raise HTTPException(400, "Slack channels aren't signed: Slack checks its own addresses.")
    own = body.secret if body else None
    made = None if own else _new_secret()
    row.secret = state.vault.encrypt((own or made or "").encode())
    row.updated_at = datetime.now(UTC)
    await record(
        session,
        actor=user.name,
        action="change",
        kind="channel",
        name=name,
        after={"signed": "new"},
    )
    await session.commit()
    return {"name": name, "signed": True, "secret": made}


@router.delete("/{name}/secret")
async def remove_secret(name: str, session: Session, user: Editor) -> dict:
    """Stop signing a channel's messages."""
    row = await _get(session, name)
    row.secret = None
    row.updated_at = datetime.now(UTC)
    await record(
        session,
        actor=user.name,
        action="change",
        kind="channel",
        name=name,
        after={"signed": False},
    )
    await session.commit()
    return {"name": name, "signed": False}


@router.post("/{name}/test")
async def test_channel(name: str, session: Session, state: State, _: Editor) -> TestResult:
    """Send a test message now and say what happened. Works on a switched-off channel too.

    No database connection is held while the receiver answers (``send_now``).
    """
    row = await _get(session, name)
    host = row.host
    outcome = await send_now(state.settings, state.vault, session, row, messages.channel_check())
    if outcome.ok:
        return TestResult(ok=True, text=f"Delivered to {host}.")
    return TestResult(ok=False, text=outcome.error or "The message wasn't delivered.")
