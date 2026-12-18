"""Unit tests for notifications: message wording, webhook and Slack bodies, repeats, backoff."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from mcpgw.notify import messages
from mcpgw.notify.delivery import MAX_BACKOFF, backoff, send
from mcpgw.notify.messages import Message, Reviewable
from mcpgw.notify.outbox import suppressed

GATEWAY = "https://mcp.example.com"
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
REPEAT = timedelta(minutes=30)


# -- review_needed -----------------------------------------------------------------------


def test_review_needed_names_server_tools_change_and_link():
    m = messages.review_needed(
        "tickets", [Reviewable("get_ticket", True, False), Reviewable("close", False, False)]
    )
    assert m.title == "tickets: 2 tool definitions wait for review"
    assert m.lines[:2] == ("get_ticket (changed)", "close (new)")
    assert any("hidden from apps until someone approves" in line for line in m.lines)
    assert not any("Hidden characters" in line for line in m.lines)
    body = messages.webhook_body(m, gateway=GATEWAY, delivery_id="7", at=NOW)
    assert body["link"] == "https://mcp.example.com/approvals"
    assert body["event"] == "review_needed" and body["id"] == "7"
    assert body["details"] == {
        "server": "tickets",
        "tools": [
            {"name": "get_ticket", "change": "changed", "hidden_characters": False},
            {"name": "close", "change": "new", "hidden_characters": False},
        ],
    }


def test_review_needed_singular_and_hidden_characters():
    m = messages.review_needed("docs", [Reviewable("search", False, True)])
    assert m.title == "docs: 1 tool definition waits for review"
    assert any(line.startswith("Hidden characters found in search") for line in m.lines)
    # Nothing was approved before, so no app loses a tool: don't say it is hidden.
    assert not any("hidden from apps" in line for line in m.lines)


def test_review_needed_long_lists_are_cut():
    tools = [Reviewable(f"t{i}", False, False) for i in range(messages.MAX_TOOLS_LISTED + 5)]
    m = messages.review_needed("big", tools)
    assert m.lines[messages.MAX_TOOLS_LISTED] == "and 5 more"
    assert len(m.lines) == messages.MAX_TOOLS_LISTED + 1
    assert len(m.details["tools"]) == len(tools)


def test_errors_are_cut_and_messages_round_trip_through_json():
    m = messages.server_down("tickets", "down", "x" * 1000)
    assert len(m.lines[0]) == messages.MAX_ERROR
    assert m.title == "tickets is down" and m.path == "/servers/tickets"
    assert messages.server_down("t", "sign_in_failed", None).title == "t can't sign in"
    again = Message.from_json(json.loads(json.dumps(m.to_json())))
    assert again == m and again.topic == "alert"
    assert messages.server_back("t").topic == "alert"
    assert messages.review_needed("t", [Reviewable("a", False, False)]).topic == "review_needed"


# -- Slack -------------------------------------------------------------------------------


def test_slack_body_has_fallback_text_button_and_escapes_markup():
    m = messages.server_down("a<b>&c", "down", "can't connect: <boom>")
    body = messages.slack_body(m, gateway=GATEWAY)
    assert body["text"] == "a<b>&c is down"  # the notification preview is plain text
    section = body["blocks"][0]["text"]
    assert section["type"] == "mrkdwn"
    assert section["text"].startswith("*a&lt;b&gt;&amp;c is down*\n")
    assert "&lt;boom&gt;" in section["text"] and "<boom>" not in section["text"]
    button = body["blocks"][1]["elements"][0]
    assert button["url"] == "https://mcp.example.com/servers/a<b>&c"
    assert button["text"]["text"] == "Open the server"
    assert body["blocks"][2]["elements"][0]["text"] == "MCP gateway at mcp.example.com"


def test_slack_body_without_link_or_lines():
    m = Message(event="alert", title="Plain")
    body = messages.slack_body(m, gateway=GATEWAY)
    assert body["blocks"][0]["text"]["text"] == "*Plain*"
    assert [b["type"] for b in body["blocks"]] == ["section", "context"]


# -- repeats -----------------------------------------------------------------------------

DOWN = messages.server_down("tickets", "down", "boom")
BACK = messages.server_back("tickets")


def test_first_alert_goes_out_and_exact_repeat_is_dropped_within_the_window():
    assert not suppressed(DOWN, None, NOW, REPEAT)
    last = ("alert", DOWN.title, NOW - timedelta(minutes=29))
    assert suppressed(DOWN, last, NOW, REPEAT)
    old = ("alert", DOWN.title, NOW - timedelta(minutes=31))
    assert not suppressed(DOWN, old, NOW, REPEAT)


def test_a_different_alert_on_the_same_subject_goes_out():
    other = messages.server_down("tickets", "sign_in_failed", None)
    assert not suppressed(other, ("alert", DOWN.title, NOW), NOW, REPEAT)


def test_recovery_only_after_an_alert_and_never_twice():
    assert suppressed(BACK, None, NOW, REPEAT)
    assert not suppressed(BACK, ("alert", DOWN.title, NOW - timedelta(days=3)), NOW, REPEAT)
    assert suppressed(BACK, ("resolved", BACK.title, NOW), NOW, REPEAT)


def test_flapping_is_shown_faithfully():
    # down, back, down again within minutes: the channel must not be left thinking it is up.
    assert not suppressed(DOWN, ("resolved", BACK.title, NOW - timedelta(minutes=1)), NOW, REPEAT)


# -- backoff -----------------------------------------------------------------------------


def test_backoff_doubles_and_stops_at_an_hour():
    first = timedelta(seconds=30)
    assert [backoff(n, first).total_seconds() for n in (1, 2, 3, 4)] == [30, 60, 120, 240]
    assert backoff(50, first) == MAX_BACKOFF


# -- egress ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    ["https://hooks.example.com/services/T0/B0/secretpart", "http://169.254.169.254/latest"],
)
async def test_send_refuses_hosts_that_are_not_allowed_and_never_shows_the_path(url):
    outcome = await send(
        "slack",
        url,
        messages.channel_check(),
        hosts={},
        local_setup=False,
        gateway=GATEWAY,
        delivery_id="1",
    )
    assert not outcome.ok and outcome.retry
    assert "not an allowed host" in outcome.error
    assert "secretpart" not in outcome.error and "/latest" not in outcome.error


async def test_send_refuses_metadata_addresses_even_when_allowed():
    from mcpgw.egress import HostRule

    url = "http://169.254.169.254/latest/meta-data"
    outcome = await send(
        "webhook",
        url,
        messages.channel_check(),
        hosts={"169.254.169.254": HostRule("169.254.169.254", "internal", True)},
        local_setup=False,
        gateway=GATEWAY,
        delivery_id="1",
    )
    assert not outcome.ok
    assert "link-local or cloud metadata" in outcome.error
