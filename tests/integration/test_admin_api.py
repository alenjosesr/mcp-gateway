"""Admin API behaviour the UI depends on. Found while building the UI (build log 17)."""

from __future__ import annotations

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from tests.helpers import SAMPLE_DOCS_KEY, docs_body, eventually

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _sign_in(stack, name: str) -> dict:
    return next(s for s in stack.api("GET", "/api/sign-ins").json() if s["name"] == name)


async def test_bad_sign_in_name_is_a_400_not_a_500(stack, samples):
    body = docs_body(samples, name="bad-sign-in-name")
    body["sign_in"]["name"] = "Bad_Name"
    r = stack.api("POST", "/api/servers", json=body)
    assert r.status_code == 400, r.text
    assert "lowercase" in r.json()["detail"]
    # The failed request left nothing behind.
    assert stack.api("GET", "/api/servers/bad-sign-in-name").status_code == 404


async def test_long_server_name_gets_a_valid_default_sign_in_name(stack, samples):
    name = "a-server-with-a-really-long-name-x"  # 34 characters
    body = docs_body(samples, name=name)
    del body["sign_in"]["name"]
    r = stack.api("POST", "/api/servers", json=body)
    assert r.status_code == 201, r.text
    assert stack.api("GET", f"/api/servers/{name}").json()["sign_in"]["name"] == name
    stack.api("DELETE", f"/api/servers/{name}")


async def test_changing_the_address_checks_it_is_an_address(stack):
    r = stack.api("PATCH", "/api/servers/docs", json={"url": "foo"})
    assert r.status_code == 422
    assert "full address" in r.text


async def test_rename_must_keep_the_server_prefix(stack, samples):
    """Otherwise tickets could publish a tool that looks like docs's."""
    stack.add_server(docs_body(samples, name="docs-two"), approve=False, on=False)
    item = next(a for a in stack.api("GET", "/api/approvals").json() if a["server"] == "docs-two")
    r = stack.api(
        "POST", f"/api/approvals/{item['id']}/approve", json={"exposed_name": "docs_get_page"}
    )
    assert r.status_code == 409
    assert "docs-two_" in r.json()["detail"]
    stack.api("DELETE", "/api/servers/docs-two")


async def test_the_sidebar_count_matches_the_approvals_list(stack, samples):
    """The sidebar's badge reads one count instead of the whole list (#45)."""
    stack.add_server(docs_body(samples, name="docs-counted"), approve=False, on=False)
    waiting = stack.api("GET", "/api/approvals").json()
    assert any(a["server"] == "docs-counted" for a in waiting)
    r = stack.api("GET", "/api/approvals/count")
    assert r.status_code == 200, r.text
    assert r.json() == {"pending": len(waiting)}
    stack.api("DELETE", "/api/servers/docs-counted")
    assert stack.api("GET", "/api/approvals/count").json() == {
        "pending": len(stack.api("GET", "/api/approvals").json())
    }


async def test_server_can_move_to_another_sign_in_and_delete_cleans_up(stack, samples):
    stack.add_server(docs_body(samples, name="docs-moving"), approve=False, on=False)
    assert "docs-moving" in _sign_in(stack, "docs-moving-key")["used_by"]

    # A fixed key is sent as it is, so moving to it needs the secret again.
    r = stack.api("PATCH", "/api/servers/docs-moving", json={"sign_in": "docs-key"})
    assert r.status_code == 400
    assert "secret again" in r.json()["detail"]

    r = stack.api(
        "PATCH",
        "/api/servers/docs-moving",
        json={"sign_in": "docs-key", "secrets": {"value": SAMPLE_DOCS_KEY}},
    )
    assert r.status_code == 200, r.text
    detail = stack.api("GET", "/api/servers/docs-moving").json()
    assert detail["sign_in"]["name"] == "docs-key"
    assert "docs-moving" not in _sign_in(stack, "docs-moving-key")["used_by"]
    assert "docs-moving" in _sign_in(stack, "docs-key")["used_by"]
    assert stack.api("POST", "/api/servers/docs-moving/test").json()["ok"]

    assert stack.api("PATCH", "/api/servers/docs-moving", json={"sign_in": None}).status_code == 200
    assert stack.api("GET", "/api/servers/docs-moving").json()["sign_in"] is None
    assert "docs-moving" not in _sign_in(stack, "docs-key")["used_by"]

    stack.api(
        "PATCH",
        "/api/servers/docs-moving",
        json={"sign_in": "docs-key", "secrets": {"value": SAMPLE_DOCS_KEY}},
    )
    assert stack.api("DELETE", "/api/servers/docs-moving").status_code == 200
    assert "docs-moving" not in _sign_in(stack, "docs-key")["used_by"]


async def test_changes_have_ids_and_bare_api_path_is_json(stack):
    rows = stack.api("GET", "/api/activity/changes").json()
    assert rows and all(isinstance(r["id"], int) for r in rows)
    r = stack.api("GET", "/api")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")


async def test_a_servers_history_keeps_its_changes_however_much_happens_elsewhere(stack, samples):
    """History read the newest changes of the whole installation, then filtered (#47)."""
    stack.add_server(docs_body(samples, name="docs-history"), on=False)
    for owner in ("a", "b", "c"):  # newer changes elsewhere, one with a look-alike name
        assert stack.api("PATCH", "/api/servers/docs", json={"owner": owner}).status_code == 200
    rows = stack.api("GET", "/api/activity/changes?server=docs-history&limit=3").json()
    assert len(rows) == 3
    assert all(
        (r["kind"] == "server" and r["name"] == "docs-history")
        or (r["kind"] == "tool" and r["name"].startswith("docs-history/"))
        for r in rows
    ), rows
    assert any(r["kind"] == "tool" and r["action"] == "approve" for r in rows)
    # "docs" doesn't take in docs-history's tools.
    docs = stack.api("GET", "/api/activity/changes?server=docs").json()
    assert docs and all(r["name"] == "docs" or r["name"].startswith("docs/") for r in docs)
    stack.api("DELETE", "/api/servers/docs-history")


async def test_tools_waiting_for_review_show_the_pending_definition(stack, samples):
    """The Tools page showed no description or marks for a tool nobody approved yet."""
    stack.add_server(docs_body(samples, name="docs-waiting"), approve=False, on=True)

    async def listed():
        rows = [t for t in stack.api("GET", "/api/tools").json() if t["server"] == "docs-waiting"]
        return rows if len(rows) == 2 else None

    rows = {t["tool"]: t for t in await eventually(listed)}
    page = rows["get_page"]
    assert page["state"] == "needs_review"
    assert page["description"] == "Read one documentation page."
    assert page["may_change_data"] is False  # readOnlyHint, read from the pending definition
    assert page["destructive"] is False
    assert page["definition_pending"] is True
    # Approved tools still show their approved definition.
    approved = next(t for t in stack.api("GET", "/api/tools").json() if t["server"] == "docs")
    assert approved["definition_pending"] is False
    assert approved["description"]

    # A rejected definition is not waiting for anyone: it isn't shown as pending.
    pending = stack.api("GET", "/api/approvals").json()
    search = next(p for p in pending if p["server"] == "docs-waiting" and p["tool"] != "get_page")
    assert stack.api("POST", f"/api/approvals/{search['id']}/reject").status_code == 200

    async def rejected():
        rows = {
            t["tool"]: t
            for t in stack.api("GET", "/api/tools").json()
            if t["server"] == "docs-waiting"
        }
        row = rows[search["tool"]]
        return row if not row["definition_pending"] else None

    row = await eventually(rejected)
    assert row["description"] == "" and row["may_change_data"] is None, row
    stack.api("DELETE", "/api/servers/docs-waiting")


async def test_a_rejected_tool_says_rejected_and_stays_hidden(stack, samples):
    """A tool whose only definition was rejected said "waiting for review" on the Tools page."""
    stack.add_server(docs_body(samples, name="docs-rejected"), approve=False, on=True)
    pending = [
        p for p in stack.api("GET", "/api/approvals").json() if p["server"] == "docs-rejected"
    ]
    page = next(p for p in pending if p["tool"] == "get_page")
    other = next(p for p in pending if p["tool"] != "get_page")
    assert stack.api("POST", f"/api/approvals/{page['id']}/approve", json={}).status_code == 200
    assert stack.api("POST", f"/api/approvals/{other['id']}/reject").status_code == 200
    every = stack.add_app("rejected-all", [{"server": "docs-rejected", "tools": "all-approved"}])
    named = stack.add_app("rejected-named", [{"server": "docs-rejected", "tools": [other["tool"]]}])

    want = {"get_page": "ok", other["tool"]: "rejected"}

    async def states():
        rows = [t for t in stack.api("GET", "/api/tools").json() if t["server"] == "docs-rejected"]
        return rows if {t["tool"]: t["state"] for t in rows} == want else None

    rows = {t["tool"]: t for t in await eventually(states)}
    hidden = rows[other["tool"]]["name"]
    assert rows[other["tool"]]["apps"] == ["rejected-named"]  # only a named rule covers it

    async def listed(copy: int, key: str) -> set[str]:
        async with Client(stack.mcp(copy), auth=key) as c:
            return {t.name for t in await c.list_tools()}

    for copy in (0, 1):

        async def sees_the_approved_tool(copy=copy):
            return "docs-rejected_get_page" in await listed(copy, every)

        await eventually(sees_the_approved_tool)  # the copy has the new rules and approvals
        assert hidden not in await listed(copy, every)
        assert hidden not in await listed(copy, named)
        # Apps are refused exactly as before: unknown without a rule, unavailable with one.
        async with Client(stack.mcp(copy), auth=every) as c:
            with pytest.raises(ToolError, match="Unknown tool"):
                await c.call_tool(hidden, {})
        async with Client(stack.mcp(copy), auth=named) as c:
            with pytest.raises(ToolError, match=f"^{hidden} is not available right now"):
                await c.call_tool(hidden, {})

    for app in ("rejected-all", "rejected-named"):
        stack.api("DELETE", f"/api/apps/{app}")
    stack.api("DELETE", "/api/servers/docs-rejected")


async def test_a_key_name_longer_than_the_column_is_a_422_not_a_500(stack):
    """The UI caps key names at 100 characters; the API must refuse longer ones itself."""
    stack.add_app("named-keys", [])
    r = stack.api("POST", "/api/apps/named-keys/keys", json={"name": "k" * 101, "days": 30})
    assert r.status_code == 422, r.text
    r = stack.api("POST", "/api/apps/named-keys/keys", json={"name": "k" * 100, "days": 30})
    assert r.status_code == 201, r.text
    stack.api("DELETE", "/api/apps/named-keys")
