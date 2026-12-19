"""Unit tests for the context budget: the token estimate, the levels and what an app is served."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest

from mcpgw import budget
from mcpgw.registry.snapshot import AppSnap, RuleSnap, ServerSnap, Snapshot, ToolSnap

TICKETS = uuid.uuid4()
DOCS = uuid.uuid4()


def _tool(server_id, server, name, state="ok", description="Get one ticket.", **extra) -> ToolSnap:
    definition = {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": {"number": {"type": "integer"}}},
        **extra,
    }
    return ToolSnap(
        server_id,
        server,
        name,
        f"{server}_{name}",
        state,
        uuid.uuid4(),
        definition,
        (),
        ever_approved=True,
    )


def _server(server_id, name) -> ServerSnap:
    return ServerSnap(server_id, name, name, "", 30, 10, False, None, ())


def _snapshot(*tools: ToolSnap) -> Snapshot:
    return Snapshot(
        datetime.now(UTC),
        servers={"tickets": _server(TICKETS, "tickets"), "docs": _server(DOCS, "docs")},
        tools={t.exposed_name: t for t in tools},
    )


def _app(*rules: RuleSnap) -> AppSnap:
    return AppSnap(uuid.uuid4(), "a", 60, rules)


def test_estimate_is_characters_of_compact_json_over_four():
    listed = {"name": "x", "description": "abc"}
    text = json.dumps(listed, separators=(",", ":"))
    assert budget.estimate_tokens(listed) == -(-len(text) // 4)
    assert budget.estimate_tokens({"name": "x" * 400}) == 103  # 411 characters


def test_estimate_grows_with_the_definition():
    short = budget.listed_form(_tool(TICKETS, "tickets", "get_ticket", description="Get."))
    long = budget.listed_form(_tool(TICKETS, "tickets", "get_ticket", description="Get. " * 200))
    assert budget.estimate_tokens(long) > budget.estimate_tokens(short) + 200


def test_listed_form_is_what_tools_list_sends():
    form = budget.listed_form(
        _tool(
            TICKETS,
            "tickets",
            "get_ticket",
            outputSchema={"type": "object", "x-fastmcp-wrap-result": True},
        )
    )
    assert form["name"] == "tickets_get_ticket"  # the name apps see on /mcp
    assert form["inputSchema"]["properties"] == {"number": {"type": "integer"}}
    assert "x-fastmcp-wrap-result" not in form["outputSchema"]  # dropped, as when listed
    assert "_meta" not in form


@pytest.mark.parametrize(
    ("tools", "tokens", "expected"),
    [
        (0, 0, "ok"),
        (30, 15_000, "ok"),  # at the line is still fine
        (31, 0, "warn"),
        (1, 15_001, "warn"),
        (50, 30_000, "warn"),
        (51, 0, "high"),
        (1, 30_001, "high"),
        (31, 30_001, "high"),  # the worse of the two wins
    ],
)
def test_levels(tools, tokens, expected):
    assert budget.level(tools, tokens) == expected


def test_served_matches_the_rule_check_and_lists_only_working_tools():
    snapshot = _snapshot(
        _tool(TICKETS, "tickets", "get_ticket"),
        _tool(TICKETS, "tickets", "delete_ticket"),
        _tool(TICKETS, "tickets", "slow_report", state="server_down"),
        _tool(DOCS, "docs", "search_docs"),
    )
    app = _app(
        RuleSnap(TICKETS, None, None),
        RuleSnap(DOCS, frozenset({"nothing_like_it"}), None),
    )
    names = [t.exposed_name for t in budget.served(snapshot, app)]
    assert names == ["tickets_delete_ticket", "tickets_get_ticket"]
    # An all-approved rule turned into a list must keep the tool that is down right now.
    assert budget.covers(snapshot, TICKETS) == ["delete_ticket", "get_ticket", "slow_report"]


def test_covers_is_what_all_approved_gives_whatever_the_other_rules_say():
    never = ToolSnap(
        TICKETS, "tickets", "draft", "tickets_draft", "needs_review", ever_approved=False
    )
    snapshot = _snapshot(_tool(TICKETS, "tickets", "get_ticket"), never)
    # Only ever-approved tools: a list naming "draft" doesn't make all-approved give it.
    assert budget.covers(snapshot, TICKETS) == ["get_ticket"]
    assert budget.covers(snapshot, DOCS) == []


def test_budget_counts_rules_for_some_groups_as_the_longest_list():
    snapshot = _snapshot(
        _tool(TICKETS, "tickets", "get_ticket"),
        _tool(TICKETS, "tickets", "delete_ticket"),
        _tool(DOCS, "docs", "search_docs"),
    )
    app = budget.app_snap(
        uuid.uuid4(),
        "a",
        [
            RuleSnap(TICKETS, frozenset({"get_ticket"}), None),
            RuleSnap(TICKETS, frozenset({"delete_ticket"}), frozenset({"leads"})),
            RuleSnap(DOCS, None, frozenset({"staff"})),
        ],
    )
    names = [t.exposed_name for t in budget.served(snapshot, app)]
    assert names == ["docs_search_docs", "tickets_delete_ticket", "tickets_get_ticket"]


def test_summary_adds_up_the_served_tools():
    tools = [_tool(TICKETS, "tickets", f"t{i}", description="x" * 2000) for i in range(10)]
    snapshot = _snapshot(*tools)
    each = budget.estimate_tokens(budget.listed_form(tools[0]))
    out = budget.summary(snapshot, _app(RuleSnap(TICKETS, None, None)))
    assert out["tools"] == 10
    assert out["tokens"] == pytest.approx(each * 10, abs=10)
    assert out["level"] == budget.level(10, out["tokens"])
    assert budget.summary(snapshot, _app())["tools"] == 0
    assert budget.summary(None, _app()) == {"tools": 0, "tokens": 0, "level": "ok"}


def test_estimates_are_worked_out_once_per_snapshot():
    snapshot = _snapshot(_tool(TICKETS, "tickets", "get_ticket"))
    first = budget.tool_tokens(snapshot)
    assert budget.tool_tokens(snapshot) is first
    assert budget.tool_tokens(_snapshot(_tool(TICKETS, "tickets", "get_ticket"))) is not first


def test_try_it_runs_are_read_with_the_partial_index_predicate():
    """Postgres uses ``ix_call_log_try_it`` only if the query repeats its predicate literally.

    A bound parameter for ``via`` would not match it in a generic plan.
    """
    from sqlalchemy.dialects import postgresql

    from mcpgw.api.apps import _try_it_runs
    from mcpgw.db.models import CallLog

    (index,) = [i for i in CallLog.__table__.indexes if i.name == "ix_call_log_try_it"]
    predicate = str(index.dialect_options["postgresql"]["where"])
    assert [c.name for c in index.columns] == ["app", "ts"]
    sql = str(_try_it_runs("busy", datetime.now(UTC)).compile(dialect=postgresql.dialect()))
    assert predicate == "via = 'try_it'"
    assert "call_log.via = 'try_it'" in sql
    assert "call_log.app = " in sql and "call_log.ts >= " in sql
