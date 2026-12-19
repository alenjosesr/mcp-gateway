"""Context budget: how much of a model's context an app's tool list takes.

Why this exists: many MCP clients put every listed tool's name, description
and input schema into the model's context before the first question. Around
58 tools cost about 55k tokens, and models pick the wrong tool more often past
roughly 30 to 50 tools (getunblocked.com/blog/mcp-tool-overload,
toolrouter.com/blog/too-many-mcp-tools). The gateway knows exactly which tools
it serves each app, and its call counts know which ones the app uses, so it
can show the cost and point at tools nobody calls.

The token figure is an estimate, on purpose without a tokenizer: every model
counts differently, and clients wrap tools in their own format. We serialise
each tool exactly as ``tools/list`` returns it (the same ``GatewayTool`` the
``/mcp`` endpoint builds) and count about 4 characters of JSON per token.
"""

from __future__ import annotations

import json
import math
import uuid
from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import select

from mcpgw.db.models import Rule
from mcpgw.gateway.tool import GatewayTool
from mcpgw.registry.snapshot import AppSnap, RuleSnap, Snapshot, ToolSnap
from mcpgw.rules import rule_matches

#: About 4 characters per token for JSON text. A rough, model-independent rule.
CHARS_PER_TOKEN = 4

# When a tool list starts to hurt. 30 to 50 tools is where tool choice gets
# worse; 58 tools measured about 55k tokens, so about 15k and 30k tokens are
# where a list is already a noticeable and then a large part of the context.
# Sources: getunblocked.com/blog/mcp-tool-overload,
# toolrouter.com/blog/too-many-mcp-tools.
WARN_TOOLS = 30
WARN_TOKENS = 15_000
HIGH_TOOLS = 50
HIGH_TOKENS = 30_000

#: How far back "unused" looks, at most. Call counts are kept for MCPGW_LOG_DAYS.
WINDOW_DAYS = 30

ESTIMATE_NOTE = (
    "An estimate: about 4 characters per token of the tool list as JSON, "
    "exactly as the gateway sends it. Real counts differ by model and client."
)


def estimate_tokens(listed: dict) -> int:
    """Estimated tokens of one tool as ``tools/list`` sends it."""
    text = json.dumps(listed, separators=(",", ":"), ensure_ascii=False)
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def level(tools: int, tokens: int) -> str:
    """``ok``, ``warn`` or ``high``: whichever of the two measures is worse."""
    if tools > HIGH_TOOLS or tokens > HIGH_TOKENS:
        return "high"
    if tools > WARN_TOOLS or tokens > WARN_TOKENS:
        return "warn"
    return "ok"


def listed_form(tool: ToolSnap) -> dict:
    """One tool exactly as an app receives it in ``tools/list`` on ``/mcp``."""
    built = GatewayTool.build(None, tool, None)
    return built.to_mcp_tool().model_dump(mode="json", by_alias=True, exclude_none=True)


# One entry: the last snapshot and its per-tool estimates. A snapshot is
# replaced, never changed, so the estimates are worked out once per reload.
_cache: dict[str, tuple[Snapshot, dict[str, int]]] = {}


def tool_tokens(snapshot: Snapshot) -> dict[str, int]:
    """Estimated tokens of every listed tool, by exposed name."""
    last = _cache.get("last")
    if last is None or last[0] is not snapshot:
        tokens = {
            name: estimate_tokens(listed_form(t))
            for name, t in snapshot.tools.items()
            if t.state == "ok"
        }
        last = _cache["last"] = (snapshot, tokens)
    return last[1]


def served(snapshot: Snapshot, app: AppSnap) -> list[ToolSnap]:
    """The tools ``tools/list`` on ``/mcp`` gives this app, in its order."""
    return sorted(
        (t for t in snapshot.tools.values() if t.state == "ok" and rule_matches(app, t)),
        key=lambda t: t.exposed_name,
    )


def covers(snapshot: Snapshot, server_id: uuid.UUID) -> list[str]:
    """Original names of every tool an ``all-approved`` rule on one server gives, served or not.

    Turning such a rule into a list must keep tools that are only briefly
    unlisted (server down, a new version waiting for review). It doesn't depend
    on the app's other rules, so a rule for some groups never takes on tools
    that only another rule gives, and the other way round.
    """
    return sorted(
        t.original_name
        for t in snapshot.tools.values()
        if t.server_id == server_id and t.ever_approved
    )


def summary(snapshot: Snapshot | None, app: AppSnap) -> dict:
    """Tool count, estimated tokens and level, for the apps list and the overview."""
    if snapshot is None:
        return {"tools": 0, "tokens": 0, "level": "ok"}
    tools = served(snapshot, app)
    tokens = tool_tokens(snapshot)
    total = sum(tokens.get(t.exposed_name, 0) for t in tools)
    return {"tools": len(tools), "tokens": total, "level": level(len(tools), total)}


def app_snap(app_id: uuid.UUID, name: str, rules: Iterable[RuleSnap]) -> AppSnap:
    """An app as the budget sees it, from its stored rules.

    Built from the database rather than taken from the snapshot, so an app
    that is switched off still shows what it gets when on, and a rule just
    changed shows at once instead of after the next reload.

    Rules for some groups count as if the person were in every group: the
    budget is the longest list anyone using the app can get, and a tool only a
    group gets can still be found and taken out.
    """
    return AppSnap(app_id, name, 0, tuple(RuleSnap(r.server_id, r.tools, None) for r in rules))


async def stored_rules(session, app_id: uuid.UUID | None = None) -> dict:
    """Every app's stored rules as the rule check sees them, or one app's."""
    query = select(Rule.app_id, Rule.server_id, Rule.tools, Rule.groups)
    if app_id is not None:
        query = query.where(Rule.app_id == app_id)
    rules: dict[uuid.UUID, list[RuleSnap]] = defaultdict(list)
    for owner, server_id, tools, groups in (await session.execute(query)).all():
        rules[owner].append(
            RuleSnap(
                server_id,
                frozenset(tools) if tools is not None else None,
                frozenset(groups) if groups else None,
            )
        )
    return rules
