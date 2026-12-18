"""Unit tests for one server's address, /mcp/{server} (gateway/address.py)."""

from __future__ import annotations

import pytest

from mcpgw.gateway.address import current_server, exposed_name, server_in_path, short_name


@pytest.mark.parametrize(
    ("path", "server"),
    [
        ("/mcp/tickets", "tickets"),
        ("/mcp/my-docs/", "my-docs"),
        ("/mcp", None),
        ("/mcp/", None),
        ("/mcp/Tickets", None),
        ("/mcp/tick_ets", None),
        ("/mcp/a/b", None),
        ("/mcp/.well-known", None),
        ("/api/tickets", None),
    ],
)
def test_server_in_path(path, server):
    assert server_in_path(path) == server


def test_short_names_drop_exactly_the_server_prefix():
    assert short_name("tickets", "tickets_get_ticket") == "get_ticket"
    assert short_name("tickets", "tickets_") is None
    assert short_name("tickets", "docs_get_page") is None
    assert short_name("a", "a-b_c") is None


def test_outside_a_request_there_is_no_server():
    assert current_server() is None
    assert exposed_name("tickets_get_ticket") == "tickets_get_ticket"
