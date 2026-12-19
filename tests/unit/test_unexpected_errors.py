"""Audit finding 10 (#42): an exception nobody planned for, on the call path.

It used to be logged as ``ok``, and FastMCP sent its text to the app, which
can hold SQL or addresses. These calls go through the real FastMCP server,
because the text is added there, after ``GatewayTool.run`` has ended.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx2
import pytest
from fastmcp import Client
from fastmcp.server.auth import AccessToken
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from mcpgw.gateway import tool as tool_module
from mcpgw.gateway.calllog import CallLogWriter, observed
from mcpgw.gateway.limits import Limits
from mcpgw.gateway.server import build_mcp
from mcpgw.registry.snapshot import AppSnap, CopySnap, RuleSnap, ServerSnap, Snapshot, ToolSnap
from mcpgw.sign_in.headers import SignedRequest
from mcpgw.sign_in.renewal import SignInFailed

LEAK = "SELECT token FROM sign_ins WHERE host = 'db.internal.example'"


def _gateway(keeper=None):
    """The real ``/mcp`` server with one app that may call ``tickets_get_ticket``."""
    copy = CopySnap(uuid.uuid4(), "https://tickets.example/mcp", "up", None, None)
    sign_in = SimpleNamespace(id=uuid.uuid4(), version="1", all_secrets=lambda: [])
    server = ServerSnap(uuid.uuid4(), "tickets", "", "", 5, 5, False, sign_in, (copy,))
    tool = ToolSnap(
        server.id,
        "tickets",
        "get_ticket",
        "tickets_get_ticket",
        "ok",
        definition={"inputSchema": {"type": "object", "properties": {}}},
        copies=(copy.id,),
        ever_approved=True,
    )
    app = AppSnap(uuid.uuid4(), "bot", 60, (RuleSnap(server.id, None, None),))
    snapshot = Snapshot(
        datetime.now(UTC),
        servers={"tickets": server},
        tools={tool.exposed_name: tool},
        apps={app.id: app},
    )
    state = SimpleNamespace(
        settings=SimpleNamespace(audience="test", local_setup=True, max_result_bytes=1024),
        holder=SimpleNamespace(
            current=snapshot,
            is_stale=lambda: False,
            vault=SimpleNamespace(derive=lambda name: [b"k" * 32]),
        ),
        keeper=keeper,
        limits=Limits(),
        calllog=CallLogWriter(db=None, people="id"),  # type: ignore[arg-type]
        copy_id="gw1",
        oidc=None,
    )
    mcp, provider = build_mcp(state)  # type: ignore[arg-type]
    provider.rebuild(snapshot)
    return mcp, app


async def _call(mcp, app):
    """Call the tool as ``app``: what the app reads, and the call's log line."""
    token = AccessToken(token="t", client_id=app.name, scopes=[], claims={"app_id": str(app.id)})
    reset = auth_context_var.set(AuthenticatedUser(token))
    try:
        with observed() as seen:
            async with Client(mcp) as client:
                result = await client.call_tool_mcp("tickets_get_ticket", {})
    finally:
        auth_context_var.reset(reset)
    assert result.is_error
    [record] = seen
    return result.content[0].text, record


@pytest.fixture
def allow_every_address(monkeypatch):
    async def check_url(*args, **kwargs):
        return None

    monkeypatch.setattr(tool_module, "check_url", check_url)


async def test_an_unexpected_error_is_logged_as_an_error_and_its_text_stays_here(monkeypatch):
    async def sign(*args, **kwargs):
        raise RuntimeError(LEAK)

    monkeypatch.setattr(tool_module, "sign", sign)
    text, record = await _call(*_gateway())

    assert record.result == "error"
    assert record.detail == "RuntimeError"  # the kind only, never the text
    assert "SELECT" not in text and "db.internal.example" not in text


async def test_a_sign_in_that_fails_on_the_retry_after_a_401_is_a_failed_sign_in(
    monkeypatch, allow_every_address
):
    """The new token arrived, but a certificate file can't be read any more."""

    async def sign(sign_in, keeper, token=None):
        if token is not None:
            raise SignInFailed("can't read the client certificate file")
        return SignedRequest(headers={}, token="old token", secrets=[])

    async def renew_after_refusal(sign_in, token):
        return "new token"

    async def run(self, arguments, context):
        response = httpx2.Response(401, request=httpx2.Request("POST", "https://tickets.example"))
        raise httpx2.HTTPStatusError("401", request=response.request, response=response)

    monkeypatch.setattr(tool_module, "sign", sign)
    monkeypatch.setattr(tool_module.ProxyTool, "run", run)
    keeper = SimpleNamespace(renew_after_refusal=renew_after_refusal)
    text, record = await _call(*_gateway(keeper))

    assert record.result == "sign_in_failed"
    assert text == "tickets is not available right now"
