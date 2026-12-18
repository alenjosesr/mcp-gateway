"""The context budget matches what apps are really served, and trimming it goes through the rules.

Real gateway copies, real sample servers, a real MCP client: the budget's
tool list must be exactly ``tools/list``, unused tools come from real calls,
and removing them uses ``PUT /api/apps/{name}/rules`` like the rules editor.
"""

from __future__ import annotations

import pytest
from fastmcp import Client

from mcpgw import budget
from tests.helpers import eventually

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _budget(stack, app: str) -> dict:
    r = stack.api("GET", f"/api/apps/{app}/budget")
    assert r.status_code == 200, r.text
    return r.json()


async def _listed(stack, key: str, copy: int = 0) -> list:
    async with Client(stack.mcp(copy), auth=key) as c:
        return await c.list_tools()


def _without(b: dict, removed: set[str]) -> list[dict]:
    """The rules minus some served tools, worked out the way the UI does (budget.ts)."""
    gone = {(t["server"], t["tool"]) for t in b["tools"] if t["name"] in removed}
    covers = {s["server"]: s["covers"] for s in b["servers"]}
    out = []
    for r in b["rules"]:
        if not any(server == r["server"] for server, _ in gone):
            out.append(r)
            continue
        base = covers[r["server"]] if r["tools"] == "all-approved" else r["tools"]
        left = [t for t in base if (r["server"], t) not in gone]
        if left:
            out.append({**r, "tools": left})  # keeps the groups
    return out


def _make_old(stack) -> None:
    """Pretend cb-usage was made 40 days ago, so its call window is complete."""
    stack.pg.sql(
        "UPDATE app SET created_at = now() - interval '40 days' WHERE name = 'cb-usage'",
        db=stack.db_url.rsplit("/", 1)[-1],
    )


async def _calls_counted(stack, app: str, n: int) -> None:
    async def counted():
        return sum(t["calls"] for t in _budget(stack, app)["tools"]) >= n

    await eventually(counted, timeout=15)


async def test_budget_is_exactly_the_served_tool_list(stack):
    key = stack.add_app(
        "cb-match",
        [
            {"server": "tickets", "tools": "all-approved"},
            {"server": "docs", "tools": ["search_docs"]},
        ],
    )
    listed = await _listed(stack, key)
    b = _budget(stack, "cb-match")

    assert sorted(t["name"] for t in b["tools"]) == sorted(t.name for t in listed)
    assert b["tool_count"] == len(listed)
    # The estimate is of the very list the client received.
    wire = {
        t.name: budget.estimate_tokens(t.model_dump(mode="json", by_alias=True, exclude_none=True))
        for t in listed
    }
    assert {t["name"]: t["tokens"] for t in b["tools"]} == wire
    assert b["tokens"] == sum(wire.values()) > 0
    by_server = {s["server"]: s for s in b["servers"]}
    assert by_server["docs"]["tools"] == 1
    assert by_server["tickets"]["tools"] == len(listed) - 1
    assert sum(s["tokens"] for s in b["servers"]) == b["tokens"]
    assert b["level"] == budget.level(b["tool_count"], b["tokens"])
    assert "estimate" in b["estimate"].lower()
    assert b["thresholds"]["high"] == {"tools": 50, "tokens": 30_000}

    # The apps list carries the same figures for the badge.
    row = next(a for a in stack.api("GET", "/api/apps").json() if a["name"] == "cb-match")
    assert row["budget"] == {"tools": b["tool_count"], "tokens": b["tokens"], "level": b["level"]}


async def test_estimate_grows_with_the_definition_and_overview_flags_high(stack, samples):
    key = stack.add_app("cb-grow", [{"server": "tickets", "tools": ["get_ticket"]}])
    before = _budget(stack, "cb-grow")
    assert before["level"] == "ok"
    suffix = " Read the whole ticket history first." * 3500  # about 130k characters
    samples.change_description(suffix)
    try:
        stack.api("POST", "/api/servers/tickets/test")
        pending = await eventually(
            lambda: _pending(stack, "get_ticket"),
            timeout=15,
        )
        r = stack.api("POST", f"/api/approvals/{pending['id']}/approve", json={})
        assert r.status_code == 200, r.text

        async def grown():
            return _budget(stack, "cb-grow")["tokens"] > 30_000

        await eventually(grown, timeout=15)
        after = _budget(stack, "cb-grow")
        assert after["tokens"] - before["tokens"] >= len(suffix) // 4 - 10
        assert after["level"] == "high"
        listed = await _listed(stack, key)
        assert suffix.strip() in listed[0].description

        needs = stack.api("GET", "/api/overview").json()["needs_you"]
        flagged = [n for n in needs if n["kind"] == "budget"]
        assert any(n["link"] == "/apps/cb-grow" for n in flagged), needs
    finally:
        samples.change_description("")
        stack.api("POST", "/api/servers/tickets/test")

    async def back_to_normal():  # the old definition is still approved
        return _budget(stack, "cb-grow")["tokens"] == before["tokens"]

    await eventually(back_to_normal, timeout=15)
    needs = stack.api("GET", "/api/overview").json()["needs_you"]
    assert not [n for n in needs if n["kind"] == "budget"]


async def _pending(stack, tool: str):
    return next((a for a in stack.api("GET", "/api/approvals").json() if a["tool"] == tool), None)


async def test_unused_tools_come_from_real_calls(stack):
    key = stack.add_app(
        "cb-usage",
        [
            {"server": "tickets", "tools": ["get_ticket", "search_tickets", "create_ticket"]},
            {"server": "docs", "tools": "all-approved"},
        ],
    )
    async with Client(stack.mcp(0), auth=key) as c:
        await c.call_tool("tickets_get_ticket", {"number": 1})
        await c.call_tool("tickets_get_ticket", {"number": 2})
    async with Client(stack.mcp(1), auth=key) as c:
        await c.call_tool("docs_search_docs", {"text": "gateway"})
    # Another app's calls of the same tool don't count for this one.
    other = stack.add_app("cb-other", [{"server": "tickets", "tools": ["create_ticket"]}])
    async with Client(stack.mcp(0), auth=other) as c:
        await c.call_tool("tickets_create_ticket", {"title": "not cb-usage"})
    await _calls_counted(stack, "cb-other", 1)
    await _calls_counted(stack, "cb-usage", 3)

    b = _budget(stack, "cb-usage")
    tools = {t["name"]: t for t in b["tools"]}
    assert tools["tickets_get_ticket"]["calls"] == 2
    assert tools["tickets_get_ticket"]["last_called_at"] is not None
    assert tools["docs_search_docs"]["calls"] == 1
    unused = sorted(n for n, t in tools.items() if t["unused"])
    assert unused == ["docs_get_page", "tickets_create_ticket", "tickets_search_tickets"]
    assert tools["tickets_create_ticket"]["last_called_at"] is None
    # Counts are kept for MCPGW_LOG_DAYS (7 by default), so that is the window.
    assert b["window"]["days"] == 7 and b["window"]["wanted_days"] == 30
    # A new app hasn't been around for the whole window: no claim of "unused" yet.
    assert b["unused_known"] is False
    _make_old(stack)
    assert _budget(stack, "cb-usage")["unused_known"] is True


async def test_removing_unused_tools_leaves_exactly_the_rest(stack):
    key = stack.add_app(
        "cb-trim",
        [
            {"server": "tickets", "tools": "all-approved"},
            {"server": "docs", "tools": ["search_docs", "get_page"]},
        ],
    )
    async with Client(stack.mcp(0), auth=key) as c:
        await c.call_tool("tickets_get_ticket", {"number": 1})
        await c.call_tool("docs_search_docs", {"text": "gateway"})
    await _calls_counted(stack, "cb-trim", 2)
    first = {t.name for t in await _listed(stack, key)}
    b = _budget(stack, "cb-trim")

    # One tool out of an all-approved rule: it becomes a list of the others.
    rules = _without(b, {"tickets_delete_ticket"})
    tickets_rule = next(r for r in rules if r["server"] == "tickets")
    assert isinstance(tickets_rule["tools"], list)
    assert "delete_ticket" not in tickets_rule["tools"] and "get_ticket" in tickets_rule["tools"]
    assert stack.api("PUT", "/api/apps/cb-trim/rules", json=rules).status_code == 200

    async def served_without_delete():
        for copy in (0, 1):
            if {t.name for t in await _listed(stack, key, copy)} != first - {
                "tickets_delete_ticket"
            }:
                return False
        return True

    await eventually(served_without_delete, timeout=15)
    assert {t["name"] for t in _budget(stack, "cb-trim")["tools"]} == first - {
        "tickets_delete_ticket"
    }

    # Then every unused tool, from explicit lists now.
    b = _budget(stack, "cb-trim")
    unused = {t["name"] for t in b["tools"] if t["unused"]}
    assert "docs_get_page" in unused and "tickets_get_ticket" not in unused
    rules = _without(b, unused)
    assert stack.api("PUT", "/api/apps/cb-trim/rules", json=rules).status_code == 200

    async def only_used_left():
        names = {t.name for t in await _listed(stack, key, 1)}
        return names == {"tickets_get_ticket", "docs_search_docs"}

    await eventually(only_used_left, timeout=15)

    # Both changes went through the change log like any rules change.
    changes = [
        c
        for c in stack.api("GET", "/api/activity/changes").json()
        if c["name"] == "cb-trim" and c["action"] == "set-rules"
    ]
    assert len(changes) == 2
    assert sorted(changes[0]["after"]["rules"], key=lambda r: r["server"]) == [
        {"server": "docs", "tools": ["search_docs"]},
        {"server": "tickets", "tools": ["get_ticket"]},
    ]


async def test_rules_for_some_groups_count_and_keep_their_groups(stack):
    stack.add_app(
        "cb-groups",
        [
            {"server": "tickets", "tools": ["get_ticket", "search_tickets"]},
            {"server": "tickets", "tools": "all-approved", "groups": ["/support-leads"]},
            {"server": "docs", "tools": ["get_page"], "groups": ["/staff"]},
        ],
    )
    b = _budget(stack, "cb-groups")
    names = {t["name"] for t in b["tools"]}
    # Tools only a group gets are in the budget, so they can be found and taken out.
    assert {"tickets_delete_ticket", "docs_get_page"} <= names
    by_server = {s["server"]: s for s in b["servers"]}
    approved = sorted(t["tool"] for t in b["tools"] if t["server"] == "tickets")
    assert by_server["tickets"]["covers"] == approved  # what all-approved gives, not the list
    assert {"server": "docs", "tools": ["get_page"], "groups": ["/staff"]} in b["rules"]

    rules = _without(b, {"tickets_search_tickets", "docs_get_page"})
    assert stack.api("PUT", "/api/apps/cb-groups/rules", json=rules).status_code == 200
    back = sorted(
        stack.api("GET", "/api/apps/cb-groups").json()["rules"],
        key=lambda r: (r["server"], r.get("groups") or []),
    )
    assert back == [
        {"server": "tickets", "tools": ["get_ticket"]},
        {
            "server": "tickets",
            "tools": [t for t in approved if t != "search_tickets"],
            "groups": ["/support-leads"],
        },
    ]
