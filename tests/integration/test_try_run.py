"""Running a tool from Try it (ADR section 15), against real gateway processes.

A run goes through the same call path as an app's call: rules, limits, the
result size cap, sign-in and the call log. It is logged as the admin, never
uses another person's account, and has the same CSRF and origin checks as
every other change.
"""

from __future__ import annotations

import sys
import time

import httpx2
import pytest
from fastmcp import Client

from mcpgw.crypto import Vault
from mcpgw.gateway.calllog import person_label
from tests.conftest import LOGS
from tests.helpers import Stack, docs_body, eventually, tickets_body

pytestmark = pytest.mark.asyncio(loop_scope="session")

RUNS_PER_MINUTE = 40


@pytest.fixture(scope="module")
def stack(pg, samples):
    s = Stack(
        pg,
        LOGS / "test_try_run",
        extra_env={
            "MCPGW_MAX_RESULT_BYTES": "65536",
            "MCPGW_TRY_IT_RUNS_PER_MINUTE": str(RUNS_PER_MINUTE),
        },
    ).start()
    s.add_server(tickets_body(samples))
    s.add_app("helper", [{"server": "tickets", "tools": ["get_ticket", "big_result"]}])
    s.add_app("slow-helper", [{"server": "tickets", "tools": ["slow_report"]}])
    s.add_app("one-a-minute", [{"server": "tickets", "tools": ["get_ticket"]}], calls_per_minute=1)
    yield s
    s.stop()


def run(stack: Stack, app: str, tool: str, arguments: dict | None = None, **kw):
    body = {"app": app, "tool": tool, "arguments": arguments or {}, "confirm": tool, **kw}
    return stack.api("POST", "/api/try/run", json=body)


async def logged(stack: Stack, call_id: str, ts: str | None = None) -> dict:
    async def row():
        params = {"call": call_id, **({"ts": ts} if ts else {})}
        rows = stack.api("GET", "/api/activity/calls", params=params).json()["items"]
        return rows[0] if rows else None

    return await eventually(row)


async def test_an_admin_runs_get_ticket_as_an_allowed_app(stack):
    r = run(stack, "helper", "tickets_get_ticket", {"number": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["result"] == "ok"
    assert body["is_error"] is False
    assert body["steps"] is None
    assert any(c["type"] == "text" and "VPN drops" in c["text"] for c in body["content"])
    assert body["structured_content"]["title"] == "VPN drops every hour"
    assert body["duration_ms"] > 0

    row = await logged(stack, body["call_id"])
    assert row["via"] == "try_it"
    assert row["app"] == "helper"
    assert row["tool"] == "get_ticket"
    assert row["result"] == "ok"
    # The admin is the person, named as MCPGW_LOG_PEOPLE says (default: keyed hash).
    key = Vault.from_file(stack.keys_file).derive("log-people")[0]
    assert row["person"] == person_label("admin", "hash", key)

    changes = stack.api("GET", "/api/activity/changes").json()
    entry = next(c for c in changes if c["action"] == "run-tool")
    assert entry["actor"] == "admin"
    assert entry["name"] == "tickets_get_ticket"
    assert entry["after"] == {
        "app": "helper",
        "server": "tickets",
        "tool": "get_ticket",
        "call_id": body["call_id"],
    }
    assert "number" not in str(entry["after"])  # never the arguments


async def test_explain_gives_the_served_definition_to_build_the_form_from(stack):
    body = stack.api(
        "POST", "/api/try", json={"app": "helper", "tool": "tickets_get_ticket"}
    ).json()
    tool = body["tool"]
    assert tool["server"] == "tickets" and tool["name"] == "get_ticket"
    assert tool["annotations"]["readOnlyHint"] is True
    assert tool["input_schema"]["required"] == ["number"]
    assert tool["timeout_s"] == 30
    assert tool["cannot_run"] is None
    missing = stack.api("POST", "/api/try", json={"app": "helper", "tool": "nope_x"}).json()
    assert missing["tool"] is None


async def test_a_tool_the_rules_dont_allow_is_refused_with_the_explain_reason(stack):
    r = run(stack, "helper", "tickets_delete_ticket", {"number": 1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["result"] == "not_allowed"
    assert body["is_error"] is True
    explained = stack.api(
        "POST", "/api/try", json={"app": "helper", "tool": "tickets_delete_ticket"}
    ).json()
    assert body["steps"] == explained["steps"]
    assert not body["steps"][-1]["ok"]
    assert "No rule gives helper delete_ticket" in body["steps"][-1]["text"]
    row = await logged(stack, body["call_id"])
    assert (row["result"], row["via"]) == ("not_allowed", "try_it")


async def test_the_apps_rate_limit_applies(stack):
    first = run(stack, "one-a-minute", "tickets_get_ticket", {"number": 1}).json()
    second = run(stack, "one-a-minute", "tickets_get_ticket", {"number": 1}).json()
    assert first["result"] == "ok"
    assert second["result"] == "limited"
    assert "Too many calls" in second["content"][0]["text"]
    # The link from Try it finds its own row, not just the newest one, by its
    # time and ID: the call log's primary key (#50).
    row = await logged(stack, first["call_id"], first["ts"])
    assert (row["id"], row["result"], row["ts"]) == (first["call_id"], "ok", first["ts"])


async def test_the_result_size_cap_applies(stack):
    body = run(stack, "helper", "tickets_big_result", {"kilobytes": 200}).json()
    assert body["result"] == "too_large"
    assert body["is_error"] is True
    small = run(stack, "helper", "tickets_big_result", {"kilobytes": 1}).json()
    assert small["result"] == "ok"


async def test_cancelling_ends_the_call_and_the_log_says_so(stack):
    # The page's Cancel aborts the request; here the client gives up after 1 s.
    with httpx2.Client(
        base_url=stack.url(0),
        headers={"x-mcpgw-csrf": "1"},
        cookies=stack.admin.cookies,
        timeout=1.0,
    ) as browser:
        with pytest.raises(httpx2.ReadTimeout):
            browser.post(
                "/api/try/run",
                json={
                    "app": "slow-helper",
                    "tool": "tickets_slow_report",
                    "arguments": {"seconds": 8},
                    "confirm": "tickets_slow_report",
                },
            )

    async def cancelled():
        rows = stack.api("GET", "/api/activity/calls?app=slow-helper&tool=slow_report").json()[
            "items"
        ]
        return rows and rows[0]

    row = await eventually(cancelled, timeout=5)
    assert (row["result"], row["via"]) == ("cancelled", "try_it")


async def test_nobody_without_an_admin_session_can_run_tools(stack):
    body = {"app": "helper", "tool": "tickets_get_ticket", "arguments": {"number": 1}}
    body["confirm"] = body["tool"]
    # No session at all.
    r = httpx2.post(f"{stack.url(0)}/api/try/run", json=body, headers={"x-mcpgw-csrf": "1"})
    assert r.status_code == 401
    # An app's own key is never an admin credential.
    key = stack.add_app("key-holder", [{"server": "tickets", "tools": ["get_ticket"]}])
    r = httpx2.post(
        f"{stack.url(0)}/api/try/run",
        json=body,
        headers={"x-mcpgw-csrf": "1", "Authorization": f"Bearer {key}"},
    )
    assert r.status_code == 401


async def test_an_admin_key_never_runs_tools(stack):
    """Admin keys are for pipelines (apply, propose, export), never the console's routes."""
    created = stack.api(
        "POST",
        "/api/admin-keys",
        json={"name": "ci-try-it", "source": "pipeline", "permissions": ["apply", "propose"]},
    )
    assert created.status_code == 201, created.text
    key = created.json()["key"]
    assert key.startswith("mgwa_")
    before = len(stack.api("GET", "/api/activity/changes").json())
    body = {"app": "helper", "tool": "tickets_get_ticket", "arguments": {"number": 1}}
    r = httpx2.post(
        f"{stack.url(0)}/api/try/run",
        json={**body, "confirm": body["tool"]},
        headers={"x-mcpgw-csrf": "1", "Authorization": f"Bearer {key}"},
    )
    assert r.status_code == 403, r.text
    assert "only for mcpgw apply, propose and export" in r.json()["detail"]
    after = stack.api("GET", "/api/activity/changes").json()
    assert len(after) == before  # nothing ran, so nothing is on record


async def test_csrf_origin_and_confirmation_are_checked_before_anything_runs(stack):
    body = {"app": "helper", "tool": "tickets_get_ticket", "arguments": {"number": 3}}
    cookies = stack.admin.cookies
    before = len(stack.api("GET", "/api/activity/changes").json())

    no_csrf = httpx2.post(f"{stack.url(0)}/api/try/run", json=body, cookies=cookies)
    assert no_csrf.status_code == 403
    other_site = httpx2.post(
        f"{stack.url(0)}/api/try/run",
        json={**body, "confirm": body["tool"]},
        cookies=cookies,
        headers={"x-mcpgw-csrf": "1", "Origin": "https://evil.example"},
    )
    assert other_site.status_code == 403
    unconfirmed = run(stack, "helper", "tickets_get_ticket", {"number": 3}, confirm="yes")
    assert unconfirmed.status_code == 400
    assert "tickets_get_ticket" in unconfirmed.json()["detail"]

    after = stack.api("GET", "/api/activity/changes").json()
    assert len(after) == before  # nothing ran, so nothing is on record


async def test_try_it_runs_dont_count_as_the_apps_own_use(stack):
    """The context budget's "used in the last N days" is the app's own calls only.

    An admin trying a tool says nothing about whether the app's model uses it.
    """
    key = stack.add_app(
        "budgeted", [{"server": "tickets", "tools": ["get_ticket", "search_tickets"]}]
    )
    tried = run(stack, "budgeted", "tickets_get_ticket", {"number": 1})
    assert tried.status_code == 200, tried.text
    await logged(stack, tried.json()["call_id"])
    async with Client(stack.mcp(0), auth=key) as c:
        await c.call_tool("tickets_search_tickets", {"text": "vpn"})

    async def counted():
        tools = {
            t["name"]: t for t in stack.api("GET", "/api/apps/budgeted/budget").json()["tools"]
        }
        return tools["tickets_search_tickets"]["calls"] == 1 and tools

    tools = await eventually(counted, timeout=15)
    assert tools["tickets_get_ticket"]["calls"] == 0
    assert tools["tickets_get_ticket"]["unused"] is True
    assert tools["tickets_get_ticket"]["last_called_at"] is None
    assert tools["tickets_search_tickets"]["last_called_at"] is not None


async def test_each_admin_has_a_small_rate_limit_of_their_own(stack):
    # Last in this module: it uses up the admin's runs. Unknown tools cost a
    # run too, and need no server.
    codes = [
        run(stack, "helper", "tickets_nothing_here").status_code for _ in range(RUNS_PER_MINUTE + 1)
    ]
    assert 429 in codes
    r = run(stack, "helper", "tickets_get_ticket", {"number": 1})
    assert r.status_code == 429
    assert "Try again in" in r.json()["detail"]
    assert int(r.headers["retry-after"]) >= 1


# -- a control copy, and a server that would sign in as the person ---------------


@pytest.fixture(scope="module")
def control_only(pg, samples):
    """One control-only copy (no /mcp) where ``fixed`` sign-ins count as per person."""
    s = Stack(
        pg,
        LOGS / "test_try_run_control",
        command=[sys.executable, "-m", "tests.person_sign_in_gateway"],
    ).start(copies=1, roles=["control"])
    s.add_server(tickets_body(samples, timeout_s=2))
    s.add_server(docs_body(samples))
    s.add_app(
        "both",
        [
            {"server": "tickets", "tools": ["get_ticket", "slow_report"]},
            {"server": "docs", "tools": "all-approved"},
        ],
    )
    # No /mcp here for add_app to wait on: wait until the copy's snapshot has the app.
    deadline = time.monotonic() + 10
    while not s.api("POST", "/api/try", json={"app": "both", "tool": "tickets_get_ticket"}).json()[
        "allowed"
    ]:
        assert time.monotonic() < deadline, "the control copy never loaded the new app"
        time.sleep(0.1)
    yield s
    s.stop()


async def test_a_control_only_copy_runs_tools_through_the_same_path(control_only):
    body = run(control_only, "both", "tickets_get_ticket", {"number": 2}).json()
    assert body["result"] == "ok", body
    row = await logged(control_only, body["call_id"])
    assert (row["via"], row["gateway_copy"]) == ("try_it", "gw1")


async def test_the_servers_own_time_limit_applies(control_only):
    body = run(control_only, "both", "tickets_slow_report", {"seconds": 6}).json()
    assert body["result"] == "timeout"
    assert body["duration_ms"] < 5000
    assert "did not answer in time" in body["content"][0]["text"]


async def test_a_tool_behind_a_per_person_sign_in_is_refused(control_only):
    tools = control_only.api("GET", "/api/tools").json()
    docs_tool = next(t["name"] for t in tools if t["server"] == "docs")
    before = len(control_only.api("GET", "/api/activity/changes").json())
    explained = control_only.api("POST", "/api/try", json={"app": "both", "tool": docs_tool})
    assert "another person's account" in explained.json()["tool"]["cannot_run"]
    r = run(control_only, "both", docs_tool)
    assert r.status_code == 403
    assert "never uses another person's account" in r.json()["detail"]
    # Refused before anything was sent or recorded.
    assert len(control_only.api("GET", "/api/activity/changes").json()) == before
    calls = control_only.api("GET", "/api/activity/calls?server=docs").json()["items"]
    assert calls == []
