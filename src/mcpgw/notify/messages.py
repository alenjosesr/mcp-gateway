"""What a notification says, and how it looks as a webhook body or a Slack message.

Why this exists: an approval queue nobody hears about protects nobody (ADR
section 12), and an alert that only shows on Overview reaches only people who
look (section 15). These pure functions turn an event into a ``Message`` and a
message into the body a receiver expects, so tests can check every word.

Messages hold names only: server, tool, sign-in and app names an admin
created, plus error texts that were already stripped of credentials. Never a
tool's arguments or results, never a secret, never a channel's own address.
Links point into the console, at ``MCPGW_UI_URL``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

#: What a channel can subscribe to. Recoveries come with ``alert``.
EVENTS = {
    "review_needed": "New or changed tools wait for review",
    "alert": "Alerts, and when they are resolved",
}
#: More tool names than this in one message become "and N more".
MAX_TOOLS_LISTED = 15
MAX_ERROR = 300


@dataclass(frozen=True)
class Message:
    """One notification, before it is shaped for a channel type."""

    event: str  # review_needed, alert, resolved, test
    title: str
    lines: tuple[str, ...] = ()
    path: str | None = None  # a console page, such as /approvals
    action: str | None = None  # the link's label
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def topic(self) -> str:
        """The channel subscription this message belongs to."""
        return "alert" if self.event in ("alert", "resolved") else self.event

    def to_json(self) -> dict[str, Any]:
        """For the outbox's JSON column."""
        return {**asdict(self), "lines": list(self.lines)}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Message:
        """Back from the outbox. Keys this version doesn't know are ignored.

        A newer copy may queue a message with a field an older copy, still
        running during a rolling upgrade, has never heard of.
        """
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        return cls(**{**values, "lines": tuple(data.get("lines") or ())})


@dataclass(frozen=True)
class Reviewable:
    """A tool definition that now waits for review."""

    name: str
    changed: bool  # an approved definition of this tool existed (so apps lose it now)
    hidden_characters: bool


def _error(text: str | None) -> tuple[str, ...]:
    return (text[:MAX_ERROR],) if text else ()


def review_needed(server: str, tools: list[Reviewable]) -> Message:
    """New or changed tool definitions of one server wait for review."""
    count = len(tools)
    what = "tool definition waits" if count == 1 else "tool definitions wait"
    lines = [f"{t.name} ({'changed' if t.changed else 'new'})" for t in tools[:MAX_TOOLS_LISTED]]
    if count > MAX_TOOLS_LISTED:
        lines.append(f"and {count - MAX_TOOLS_LISTED} more")
    if any(t.changed for t in tools):
        lines.append("Changed tools are hidden from apps until someone approves them.")
    hidden = [t.name for t in tools if t.hidden_characters]
    if hidden:
        lines.append(
            f"Hidden characters found in {', '.join(hidden)}. They can hide text from a "
            "reviewer that a model still reads."
        )
    return Message(
        event="review_needed",
        title=f"{server}: {count} {what} for review",
        lines=tuple(lines),
        path="/approvals",
        action="Review in the console",
        details={
            "server": server,
            "tools": [
                {
                    "name": t.name,
                    "change": "changed" if t.changed else "new",
                    "hidden_characters": t.hidden_characters,
                }
                for t in tools
            ],
        },
    )


def server_down(server: str, status: str, error: str | None) -> Message:
    """A server copy was marked down, or its sign-in keeps failing."""
    what = "can't sign in" if status == "sign_in_failed" else "is down"
    return Message(
        event="alert",
        title=f"{server} {what}",
        lines=(*_error(error), "Its tools are hidden from apps until it works again."),
        path=f"/servers/{server}",
        action="Open the server",
        details={"server": server, "status": status},
    )


def server_back(server: str) -> Message:
    """A server copy that was down passed its check again."""
    return Message(
        event="resolved",
        title=f"{server} works again",
        lines=("Its tools are back for apps.",),
        path=f"/servers/{server}",
        action="Open the server",
        details={"server": server, "status": "up"},
    )


def sign_in_refused(name: str, error: str | None) -> Message:
    """The token service keeps refusing a sign-in's secret."""
    return Message(
        event="alert",
        title=f"Sign-in {name} keeps being refused",
        lines=(
            *_error(error),
            "The gateway tries again every 15 minutes. If the secret was changed at the "
            "token service, enter the new one.",
        ),
        path="/sign-ins",
        action="Open sign-ins",
        details={"sign_in": name},
    )


def sign_in_works(name: str) -> Message:
    """A sign-in that kept being refused got a token again."""
    return Message(
        event="resolved",
        title=f"Sign-in {name} works again",
        path="/sign-ins",
        action="Open sign-ins",
        details={"sign_in": name},
    )


def many_servers_failing(failing: int, total: int) -> Message:
    """More than half of all servers failed together, so the gateway suspects itself."""
    return Message(
        event="alert",
        title="Many servers failed at once",
        lines=(
            f"{failing} of {total} servers failed within a minute. The gateway suspects its "
            "own network and marks none of them down until they recover.",
        ),
        path="/servers",
        action="Open servers",
        details={"failing": failing, "total": total},
    )


def servers_recovered() -> Message:
    """The many failing servers answer again."""
    return Message(
        event="resolved",
        title="Servers answer again",
        lines=("Fewer than half of all servers fail now.",),
        path="/servers",
        action="Open servers",
    )


def key_expiring(app: str, key: str, when: datetime) -> Message:
    """An app key expires within 14 days (the same rule as Overview)."""
    label = f" ({key})" if key else ""
    return Message(
        event="alert",
        title=f"A key of {app} expires on {when:%Y-%m-%d}",
        lines=(f"Make a new key{label} and give it to the app before then.",),
        path=f"/apps/{app}",
        action="Open the app",
        details={"app": app, "expires_at": when.isoformat()},
    )


def channel_check() -> Message:
    """What "Send test" sends."""
    return Message(
        event="test",
        title="Test message from the MCP gateway",
        lines=("If you can read this, the channel works.",),
        path="/settings",
        action="Open settings",
    )


def _link(message: Message, gateway: str) -> str | None:
    return f"{gateway.rstrip('/')}{message.path}" if message.path else None


def webhook_body(message: Message, *, gateway: str, delivery_id: str, at: datetime) -> dict:
    """A generic JSON body. ``id`` lets a receiver drop a message that arrives twice."""
    return {
        "id": delivery_id,
        "event": message.event,
        "title": message.title,
        "text": "\n".join(message.lines),
        "link": _link(message, gateway),
        "at": at.isoformat(),
        "gateway": gateway,
        "details": message.details,
    }


def _slack_escape(text: str) -> str:
    """Slack reads ``&``, ``<`` and ``>`` as markup, so names must not contain them raw."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_body(message: Message, *, gateway: str) -> dict:
    """A Slack incoming-webhook body: the title as the notification text, then blocks."""
    text = f"*{_slack_escape(message.title)}*"
    if message.lines:
        text += "\n" + "\n".join(_slack_escape(line) for line in message.lines)
    blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    link = _link(message, gateway)
    if link:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": message.action or "Open"},
                        "url": link,
                    }
                ],
            }
        )
    host = urlsplit(gateway).netloc or gateway
    blocks.append(
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"MCP gateway at {_slack_escape(host)}"}],
        }
    )
    return {"text": message.title, "blocks": blocks}
