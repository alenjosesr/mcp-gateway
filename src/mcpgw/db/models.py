"""The tables (ADR section 17), as SQLAlchemy 2 models.

Why this exists: one place that names every table and column. The Alembic
migration creates the same schema; ``tests/integration/test_schema.py`` checks
that the two agree.

``min_format`` on servers, sign-ins, apps and rules is the lowest code format
that reads the entry correctly. A copy built for an older format leaves such an
entry out instead of misreading it (ADR section 17, rule 6 in section 22).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

#: The data format this code writes and understands. Raise it when a release
#: adds a field that older code would misread (for example groups on rules).
#: 2: sign-ins with a token file, a signed assertion or a client certificate.
#: 3: rules with groups. Older code would ignore the groups and give the tool
#:    to everyone using the app, so it must leave such rules out.
CODE_FORMAT = 3
#: The format a rule with groups is stored with.
GROUPS_FORMAT = 3

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class with a consistent constraint naming scheme for migrations."""

    metadata = MetaData(naming_convention=NAMING)


def _uuid() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class Installation(Base):
    """One row: the encrypted known value that proves the key is right, and the schema format."""

    __tablename__ = "installation"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    check_value: Mapped[bytes] = mapped_column(LargeBinary)
    data_format: Mapped[int] = mapped_column(Integer, default=CODE_FORMAT)
    created_at: Mapped[datetime] = _now()


class GatewayCopy(Base):
    """Our own running copies, for the Overview page."""

    __tablename__ = "gateway_copy"
    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    role: Mapped[str] = mapped_column(String(20))
    version: Mapped[str] = mapped_column(String(40))
    started_at: Mapped[datetime] = _now()
    last_seen_at: Mapped[datetime] = _now()
    snapshot_loaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    snapshot_version: Mapped[int | None] = mapped_column(BigInteger)


class SignIn(Base):
    """How the gateway proves who it is to one or more servers."""

    __tablename__ = "sign_in"
    id: Mapped[uuid.UUID] = _uuid()
    name: Mapped[str] = mapped_column(String(40), unique=True)
    type: Mapped[str] = mapped_column(String(30))
    settings: Mapped[dict] = mapped_column(JSONB, default=dict)
    #: Encrypted JSON: {"values": {...secret fields}, "bound": {"token_url":..,"servers":{..}}}
    secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    used_by: Mapped[list[str]] = mapped_column(ARRAY(String(40)), default=list)
    source: Mapped[str] = mapped_column(String(60), default="ui")
    min_format: Mapped[int] = mapped_column(Integer, default=1)
    #: For sign-ins from a file: secret name -> ``${env:…}`` or ``${file:…}``.
    #: Not secret (it is in Git); ``control`` reads them again every minute.
    secret_refs: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class Server(Base):
    """An MCP server that offers tools."""

    __tablename__ = "server"
    id: Mapped[uuid.UUID] = _uuid()
    name: Mapped[str] = mapped_column(String(40), unique=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    #: draft, on, off, pruned. ``off`` is an admin's switch and sticks; ``pruned``
    #: means "no longer in its source's files", and ``apply`` may undo it.
    state: Mapped[str] = mapped_column(String(10), default="draft")
    owner: Mapped[str] = mapped_column(String(200), default="")
    sign_in_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sign_in.id", ondelete="SET NULL")
    )
    timeout_s: Mapped[float] = mapped_column(Float, default=30.0)
    max_in_flight: Mapped[int] = mapped_column(Integer, default=50)
    hide_errors: Mapped[bool] = mapped_column(Boolean, default=False)
    on_change: Mapped[str] = mapped_column(String(10), default="review")  # review, accept
    source: Mapped[str] = mapped_column(String(60), default="ui")
    min_format: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()


class ServerCopy(Base):
    """One running instance of a server. Releases 1 and 2 have exactly one per server."""

    __tablename__ = "server_copy"
    __table_args__ = (Index("ix_server_copy_next_check_at", "next_check_at"),)
    id: Mapped[uuid.UUID] = _uuid()
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("server.id", ondelete="CASCADE"))
    url: Mapped[str] = mapped_column(Text)
    #: new (never checked), up, down, sign_in_failed
    status: Mapped[str] = mapped_column(String(20), default="new")
    failures: Mapped[int] = mapped_column(Integer, default=0)
    sign_in_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_check_at: Mapped[datetime] = _now()
    tools_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    protocol: Mapped[str | None] = mapped_column(String(20))  # "legacy" or a modern version
    server_version: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = _now()


class SignInToken(Base):
    """The current token of a ``service_token`` sign-in, shared by all copies.

    ``sign_in_version`` is the sign-in version the token and the failure count
    belong to. A row written for another version counts as empty, so a token
    fetched with an old secret or old scopes is never used for the new ones.
    """

    __tablename__ = "sign_in_token"
    sign_in_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sign_in.id", ondelete="CASCADE"), primary_key=True
    )
    sign_in_version: Mapped[str | None] = mapped_column(String(64))
    token: Mapped[bytes | None] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generation: Mapped[int] = mapped_column(BigInteger, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = _now()


class ToolDefinition(Base):
    """One version of one tool, identified by its fingerprint."""

    __tablename__ = "tool_definition"
    __table_args__ = (
        UniqueConstraint("server_id", "original_name", "fingerprint"),
        Index("ix_tool_definition_server_state", "server_id", "state"),
    )
    id: Mapped[uuid.UUID] = _uuid()
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("server.id", ondelete="CASCADE"))
    original_name: Mapped[str] = mapped_column(String(200))
    exposed_name: Mapped[str] = mapped_column(String(200))
    fingerprint: Mapped[str] = mapped_column(String(64))
    fields: Mapped[list[str]] = mapped_column(ARRAY(String(40)))
    definition: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(10), default="pending")
    hidden_chars: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen_at: Mapped[datetime] = _now()
    decided_by: Mapped[str | None] = mapped_column(String(200))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Set when a pipeline proposed it before a rollout (``mcpgw propose``): who and from where.
    proposed_by: Mapped[str | None] = mapped_column(String(300))


class CopyTool(Base):
    """Which server copy offers which definition right now."""

    __tablename__ = "copy_tool"
    __table_args__ = (PrimaryKeyConstraint("copy_id", "definition_id"),)
    copy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("server_copy.id", ondelete="CASCADE"))
    definition_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tool_definition.id", ondelete="CASCADE")
    )


class App(Base):
    """An AI application that connects to the gateway."""

    __tablename__ = "app"
    id: Mapped[uuid.UUID] = _uuid()
    name: Mapped[str] = mapped_column(String(40), unique=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    owner: Mapped[str] = mapped_column(String(200), default="")
    state: Mapped[str] = mapped_column(String(10), default="on")  # on, off, pruned (as servers)
    calls_per_minute: Mapped[int] = mapped_column(Integer, default=600)
    source: Mapped[str] = mapped_column(String(60), default="ui")
    min_format: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = _now()


class AppClient(Base):
    """A (company login, client ID) pair and the app it belongs to (ADR section 10).

    A row without an app is a client whose valid token was refused because no
    app has its client ID yet. Gateway copies write those (at most
    ``calllog.MAX_UNKNOWN_CLIENTS``), so the Apps page can offer to add them.
    """

    __tablename__ = "app_client"
    __table_args__ = (UniqueConstraint("issuer", "client_id"),)
    id: Mapped[uuid.UUID] = _uuid()
    issuer: Mapped[str] = mapped_column(String(500))
    client_id: Mapped[str] = mapped_column(String(200))
    app_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = _now()
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApiKey(Base):
    """App keys and admin keys. Only the hash is stored; the key is shown once.

    An admin key (``kind = "admin"``, release 2) belongs to one ``source``, has
    named ``permissions`` (``apply``, ``propose``) and may name extra
    ``servers`` that its files' rules may use besides the source's own.
    """

    __tablename__ = "api_key"
    id: Mapped[uuid.UUID] = _uuid()
    kind: Mapped[str] = mapped_column(String(20), default="app")
    app_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("app.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100), default="")
    prefix: Mapped[str] = mapped_column(String(20))
    hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source: Mapped[str | None] = mapped_column(String(60))
    permissions: Mapped[list[str] | None] = mapped_column(ARRAY(String(20)))
    servers: Mapped[list[str] | None] = mapped_column(ARRAY(String(40)))


class Rule(Base):
    """App X may use these tools on server Y. ``tools`` NULL means all approved tools."""

    __tablename__ = "rule"
    __table_args__ = (Index("ix_rule_app_id", "app_id"),)
    id: Mapped[uuid.UUID] = _uuid()
    app_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app.id", ondelete="CASCADE"))
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("server.id", ondelete="CASCADE"))
    tools: Mapped[list[str] | None] = mapped_column(ARRAY(String(200)))
    groups: Mapped[list[str] | None] = mapped_column(ARRAY(String(200)))
    direct: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(60), default="ui")
    min_format: Mapped[int] = mapped_column(Integer, default=1)


class AllowedHost(Base):
    """A host the gateway may talk to, and whether it is public or internal."""

    __tablename__ = "allowed_host"
    host: Mapped[str] = mapped_column(String(255), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), default="internal")  # public, internal
    allow_http: Mapped[bool] = mapped_column(Boolean, default=False)
    sources: Mapped[list[str]] = mapped_column(ARRAY(String(60)), default=list)
    created_at: Mapped[datetime] = _now()


class AdminUser(Base):
    """The local admin: password hash, and the hash of the current one-time link."""

    __tablename__ = "admin_user"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    username: Mapped[str] = mapped_column(String(100), default="admin")
    password_hash: Mapped[str | None] = mapped_column(String(300))
    link_hash: Mapped[str | None] = mapped_column(String(64))
    link_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UiSession(Base):
    """A UI login. Stored as a hash, lasts 8 hours, can be ended from the UI.

    ``role`` is decided once, at login: ``admin`` (may change things) or
    ``viewer``. ``method`` is ``password`` (the local admin) or ``oidc`` (the
    company login). A company login also keeps ``roles_digest``, a digest of
    ``MCPGW_ADMIN_GROUPS`` and ``MCPGW_VIEWER_GROUPS`` at login, so changing
    those settings ends the sessions they made.
    """

    __tablename__ = "ui_session"
    id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20), default="admin", server_default="admin")
    method: Mapped[str] = mapped_column(String(20), default="password", server_default="password")
    display_name: Mapped[str | None] = mapped_column(String(200))
    roles_digest: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = _now()


class CallLog(Base):
    """One row per call. Partitioned by day in the migration (see ``maintenance.py``)."""

    __tablename__ = "call_log"
    __table_args__ = (
        PrimaryKeyConstraint("ts", "id"),
        Index("ix_call_log_app_ts", "app", "ts"),
        Index("ix_call_log_server_ts", "server", "ts"),
        # Few rows: lets the context budget subtract Try it runs cheaply (0008).
        Index("ix_call_log_try_it", "app", "ts", postgresql_where=text("via = 'try_it'")),
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    app: Mapped[str | None] = mapped_column(String(40))
    server: Mapped[str | None] = mapped_column(String(40))
    tool: Mapped[str | None] = mapped_column(String(200))
    result: Mapped[str] = mapped_column(String(30))
    detail: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[float] = mapped_column(Float)
    gateway_copy: Mapped[str | None] = mapped_column(String(200))
    trace_id: Mapped[str | None] = mapped_column(String(32))
    person: Mapped[str | None] = mapped_column(String(200))
    #: ``try_it`` when an admin ran the tool from the console (``person`` is the admin).
    via: Mapped[str | None] = mapped_column(String(20))


class CallStats(Base):
    """Counts and timing per minute, for charts."""

    __tablename__ = "call_stats"
    __table_args__ = (PrimaryKeyConstraint("minute", "app", "server", "tool", "result"),)
    minute: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    app: Mapped[str] = mapped_column(String(40))
    server: Mapped[str] = mapped_column(String(40))
    tool: Mapped[str] = mapped_column(String(200))
    result: Mapped[str] = mapped_column(String(30))
    count: Mapped[int] = mapped_column(Integer, default=0)
    total_ms: Mapped[float] = mapped_column(Float, default=0)
    max_ms: Mapped[float] = mapped_column(Float, default=0)
    # Calls per duration bucket (mcpgw.latency.BOUNDS_MS); NULL in rows from before 0003.
    buckets: Mapped[list[int] | None] = mapped_column(ARRAY(Integer))


class ChangeLog(Base):
    """Who changed which setting, before and after. Never secrets."""

    __tablename__ = "change_log"
    __table_args__ = (Index("ix_change_log_ts", "ts"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = _now()
    actor: Mapped[str] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(40))
    kind: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)


class NotifyChannel(Base):
    """Where alerts and review requests go: a webhook or a Slack incoming webhook.

    The address often carries its own secret (a Slack webhook URL is enough to
    post), so it is stored encrypted and never returned by the API; the UI
    shows only ``host``. ``last_*`` is the outcome of the latest delivery.
    ``secret``, if set, signs each webhook message (encrypted, never returned
    after it was first shown).
    """

    __tablename__ = "notify_channel"
    id: Mapped[uuid.UUID] = _uuid()
    name: Mapped[str] = mapped_column(String(40), unique=True)
    kind: Mapped[str] = mapped_column(String(10))  # webhook, slack
    url: Mapped[bytes] = mapped_column(LargeBinary)
    secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    host: Mapped[str] = mapped_column(String(255))
    events: Mapped[list[str]] = mapped_column(ARRAY(String(30)))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


class NotifyOutbox(Base):
    """One message for one channel, written in the same transaction as its event.

    ``control`` copies claim due rows with ``FOR UPDATE SKIP LOCKED``, so a
    restart loses nothing and two copies never send the same row at once.
    """

    __tablename__ = "notify_outbox"
    __table_args__ = (
        Index("ix_notify_outbox_due", "state", "next_attempt_at"),
        Index("ix_notify_outbox_subject", "channel_id", "subject", "created_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    channel_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notify_channel.id", ondelete="CASCADE")
    )
    event: Mapped[str] = mapped_column(String(20))  # review_needed, alert, resolved
    subject: Mapped[str] = mapped_column(String(300))
    message: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(10), default="pending")  # pending, sent, failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = _now()
    created_at: Mapped[datetime] = _now()
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
