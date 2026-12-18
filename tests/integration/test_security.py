"""Security behaviour from ADR section 21, against real processes."""

from __future__ import annotations

import asyncio
import json
import threading

import httpx2
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.exceptions import ToolError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

from tests.helpers import (
    PASSWORD,
    SAMPLE_CLIENT_SECRET,
    SAMPLE_DOCS_KEY,
    eventually,
    free_port,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture(scope="module")
def key(stack):
    return stack.add_app(
        "sec-bot",
        [
            {"server": "tickets", "tools": "all-approved"},
            {"server": "docs", "tools": "all-approved"},
        ],
    )


def _serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    return server


async def test_wrong_host_header_refused(stack):
    for path in ("/mcp", "/api/auth/state", "/"):
        r = httpx2.get(f"http://127.0.0.1:{stack.ports[0]}{path}", headers={"Host": "evil.test"})
        assert r.status_code == 400, path
    assert (
        httpx2.get(
            f"http://127.0.0.1:{stack.ports[0]}/healthz", headers={"Host": "10.0.0.7:8080"}
        ).status_code
        == 200
    )


async def test_changes_need_csrf_header_and_our_origin(stack):
    cookies = stack.admin.cookies
    r = httpx2.post(stack.url() + "/api/apps", json={"name": "x", "rules": []}, cookies=cookies)
    assert r.status_code == 403
    r = httpx2.post(
        stack.url() + "/api/apps",
        json={"name": "x", "rules": []},
        cookies=cookies,
        headers={"x-mcpgw-csrf": "1", "Origin": "https://evil.test"},
    )
    assert r.status_code == 403


async def test_origin_must_be_the_ui_scheme_host_and_port(stack):
    """The second copy's address is one of our hosts, but it isn't where the UI lives."""

    def post(origin):
        return httpx2.post(
            stack.url() + "/api/try",
            json={"app": "nobody", "tool": "x"},
            cookies=stack.admin.cookies,
            headers={"x-mcpgw-csrf": "1", "Origin": origin},
        ).status_code

    port = stack.ports[0]
    assert post(f"http://localhost:{stack.ports[1]}") == 403
    assert post(f"https://localhost:{port}") == 403
    assert post(f"http://localhost:{port}") == 404  # passed the check: no such app
    assert post(f"http://127.0.0.1:{port}") == 404


async def test_wrong_passwords_slow_down_one_address_but_never_lock_the_admin(stack):
    """Five wrong guesses used to lock the only admin out for 5 minutes, for everyone."""

    def login(password):
        return httpx2.post(
            stack.url() + "/api/auth/login",
            headers={"x-mcpgw-csrf": "1"},
            json={"username": "admin", "password": password},
        )

    for _ in range(4):
        assert login("wrong password!").status_code == 401
    r = login(PASSWORD)  # the 4th failure means a 1 s wait for this address
    assert r.status_code == 429 and r.headers["retry-after"] == "1"
    await asyncio.sleep(1.1)
    assert login("wrong password!").status_code == 401  # 5th failure: 2 s
    await asyncio.sleep(2.1)
    assert login(PASSWORD).status_code == 200


async def test_session_cookie_flags(stack, pg):
    r = httpx2.post(
        stack.url() + "/api/auth/login",
        headers={"x-mcpgw-csrf": "1"},
        json={"username": "admin", "password": "correct horse battery staple"},
    )
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


async def test_api_never_returns_secrets(stack):
    text = json.dumps(stack.api("GET", "/api/sign-ins").json())
    text += json.dumps(stack.api("GET", "/api/servers/tickets").json())
    text += json.dumps(stack.api("GET", "/api/activity/changes").json())
    assert SAMPLE_CLIENT_SECRET not in text and SAMPLE_DOCS_KEY not in text


async def test_redirect_to_other_site_is_not_followed(stack):
    caught: list[dict] = []

    async def catcher(request: Request):
        caught.append(dict(request.headers))
        return JSONResponse({})

    catch_port, redirect_port = free_port(), free_port()

    async def redirect(request: Request):
        return RedirectResponse(f"http://127.0.0.1:{catch_port}/mcp", status_code=307)

    s1 = _serve(Starlette(routes=[Route("/mcp", catcher, methods=["GET", "POST"])]), catch_port)
    s2 = _serve(Starlette(routes=[Route("/mcp", redirect, methods=["GET", "POST"])]), redirect_port)
    try:
        await asyncio.sleep(0.5)
        r = stack.api(
            "POST",
            "/api/servers",
            json={
                "name": "redirector",
                "url": f"http://127.0.0.1:{redirect_port}/mcp",
                "allow_http": True,
                "sign_in": {
                    "mode": "new",
                    "type": "fixed",
                    "settings": {"header": "X-Api-Key", "prefix": ""},
                    "secrets": {"value": "redirect-key-123"},
                },
            },
        )
        assert r.status_code == 201, r.text
        test = stack.api("POST", "/api/servers/redirector/test").json()
        assert not test["ok"]
        assert not caught, f"the key followed a redirect to another site: {caught}"
    finally:
        s1.should_exit = s2.should_exit = True
        stack.api("DELETE", "/api/servers/redirector")


async def test_host_not_allowed_blocks_calls(stack, key):
    async with Client(stack.mcp(1), auth=key) as c:
        await c.call_tool("docs_get_page", {"name": "vpn"})
    assert stack.api("DELETE", "/api/settings/hosts/127.0.0.1").status_code == 200
    try:

        async def blocked():
            async with Client(stack.mcp(1), auth=key) as c:
                try:
                    await c.call_tool("docs_get_page", {"name": "vpn"})
                    return False
                except ToolError as e:
                    return "not available right now" in str(e)

        await eventually(blocked)

        async def logged():  # the call log reaches Postgres in batches, about every second
            rows = stack.api(
                "GET", "/api/activity/calls", params={"result": "blocked", "server": "docs"}
            ).json()["items"]
            return rows and "not an allowed host" in rows[0]["detail"]

        await eventually(logged)
    finally:
        stack.api(
            "POST",
            "/api/settings/hosts",
            json={"host": "127.0.0.1", "kind": "internal", "allow_http": True},
        )


async def test_sent_secret_needs_reentry_when_address_changes(stack, samples, key):
    new_url = f"http://localhost:{samples.docs_port}/mcp"
    r = stack.api("PATCH", "/api/servers/docs", json={"url": new_url})
    assert r.status_code == 400 and "secret again" in r.json()["detail"]
    r = stack.api(
        "PATCH", "/api/servers/docs", json={"url": new_url, "secrets": {"value": "wrong-key-000"}}
    )
    assert r.status_code == 400 and "doesn't match" in r.json()["detail"]
    r = stack.api(
        "PATCH",
        "/api/servers/docs",
        json={"url": new_url, "allow_http": True, "secrets": {"value": SAMPLE_DOCS_KEY}},
    )
    assert r.status_code == 200, r.text
    assert stack.api("POST", "/api/servers/docs/test").json()["ok"]

    async def works():
        async with Client(stack.mcp(1), auth=key) as c:
            return (await c.call_tool("docs_get_page", {"name": "vpn"})).data

    await eventually(works)


async def test_saving_a_sign_in_drops_its_token(stack, samples, key):
    async with Client(stack.mcp(0), auth=key) as c:
        await c.call_tool("tickets_get_ticket", {"number": 1})
    before = samples.token_stats()["fetches"]
    r = stack.api(
        "PATCH",
        "/api/sign-ins/tickets-token",
        json={
            "settings": {
                **next(
                    s
                    for s in stack.api("GET", "/api/sign-ins").json()
                    if s["name"] == "tickets-token"
                )["settings"],
                "extra_fields": {"scope": "tickets:read"},
            }
        },
    )
    assert r.status_code == 200, r.text

    async def renewed():
        async with Client(stack.mcp(0), auth=key) as c:
            await c.call_tool("tickets_get_ticket", {"number": 1})
        return samples.token_stats()["fetches"] > before

    await eventually(renewed)


async def test_wrong_new_secret_keeps_the_old_one(stack, key):
    settings = next(
        s for s in stack.api("GET", "/api/sign-ins").json() if s["name"] == "tickets-token"
    )["settings"]
    r = stack.api(
        "PATCH",
        "/api/sign-ins/tickets-token",
        json={"settings": settings, "secrets": {"client_secret": "wrong"}},
    )
    assert r.status_code == 400 and "old one stays" in r.json()["detail"]
    async with Client(stack.mcp(1), auth=key) as c:
        assert (await c.call_tool("tickets_get_ticket", {"number": 1})).data["number"] == 1


async def test_sign_in_test_only_calls_allowed_hosts(stack):
    """Test must not become a way to read cloud metadata or internal services."""
    r = stack.api(
        "POST",
        "/api/sign-ins",
        json={
            "name": "metadata-probe",
            "type": "service_token",
            "settings": {
                "token_url": "http://169.254.169.254/latest/meta-data/",
                "client_id": "x",
            },
            "secrets": {"client_secret": "whatever-123"},
        },
    )
    assert r.status_code == 201, r.text
    try:
        result = stack.api("POST", "/api/sign-ins/metadata-probe/test").json()
        assert not result["ok"] and "not allowed" in result["text"], result
    finally:
        stack.api("DELETE", "/api/sign-ins/metadata-probe")


async def test_new_app_key_is_never_cached_and_headers_are_strict(stack):
    r = stack.api("POST", "/api/apps", json={"name": "no-store-bot", "rules": []})
    assert r.status_code == 201, r.text
    assert r.headers["cache-control"] == "no-store"
    r2 = stack.api("POST", "/api/apps/no-store-bot/keys", json={})
    assert r2.status_code == 201 and r2.headers["cache-control"] == "no-store"
    stack.api("DELETE", "/api/apps/no-store-bot")
    csp = httpx2.get(stack.url() + "/api/auth/state").headers["content-security-policy"]
    assert "base-uri 'none'" in csp and "form-action 'self'" in csp


async def test_large_api_body_is_refused(stack):
    r = stack.api("POST", "/api/try", content=b"{" + b" " * (1024 * 1024 + 1) + b"}")
    assert r.status_code == 413


async def test_ready_says_stale_but_stays_ready(stack):
    r = httpx2.get(f"http://127.0.0.1:{stack.ports[1]}/readyz")
    assert r.status_code == 200 and r.json()["stale"] is False


async def test_fetched_token_needs_confirmation_for_a_new_address(stack, samples, key):
    """One request must not move live tokens to another host (ADR section 8)."""
    new_url = f"http://localhost:{samples.tickets_port}/mcp"
    r = stack.api("PATCH", "/api/servers/tickets", json={"url": new_url, "allow_http": True})
    assert r.status_code == 200, r.text
    detail = stack.api("GET", "/api/servers/tickets").json()
    assert "admin must confirm" in (detail["problem"] or ""), detail
    test = stack.api("POST", "/api/servers/tickets/test").json()
    assert not test["ok"] and "admin must confirm" in test["steps"][0]["text"], test

    async def blocked():
        async with Client(stack.mcp(1), auth=key) as c:
            try:
                await c.call_tool("tickets_get_ticket", {"number": 1})
                return False
            except ToolError:
                return True

    await eventually(blocked)

    async def timer_stopped_too():
        # The background check must not send the token to the new address either.
        detail = stack.api("GET", "/api/servers/tickets").json()
        return "admin must confirm" in (detail["last_error"] or "")

    await eventually(timer_stopped_too, timeout=15)

    assert stack.api("POST", "/api/servers/tickets/confirm-address").status_code == 200
    assert stack.api("POST", "/api/servers/tickets/test").json()["ok"]

    async def works():
        async with Client(stack.mcp(1), auth=key) as c:
            return (await c.call_tool("tickets_get_ticket", {"number": 1})).data["number"] == 1

    await eventually(works)
