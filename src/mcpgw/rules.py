"""The one rule check: may this app use this tool? (ADR section 11)

Why this exists: listing tools and calling a tool must never disagree, so both
go through ``decide``. Nothing is allowed unless a rule allows it; there are no
deny rules, so the order of rules never matters. ``explain`` gives the same
answer in words, for the Try it page.
"""

from __future__ import annotations

from dataclasses import dataclass

from mcpgw.registry.snapshot import AppSnap, Snapshot, ToolSnap


@dataclass(frozen=True)
class Decision:
    """The answer, and the reason the log and the Try it page show."""

    allowed: bool
    reason: str


def rule_matches(app: AppSnap, tool: ToolSnap, groups: frozenset[str] | None = None) -> bool:
    """True if any of the app's rules covers this tool.

    ``groups`` are the groups of the person behind a company token, ``None``
    when there is no person (an app key, a client-credentials token).
    """
    for rule in app.rules:
        if rule.server_id != tool.server_id:
            continue
        if rule.groups is not None and not (groups and rule.groups & groups):
            continue  # a rule with groups never matches a call without a person
        if rule.tools is None:
            if tool.ever_approved:
                return True
        elif tool.original_name in rule.tools:
            return True
    return False


def groups_given(app: AppSnap, tool: ToolSnap) -> list[str]:
    """The groups whose people get this tool from the app's rules for some groups, sorted.

    The context budget's view (``budget.app_snap``): the person counts as in
    every group the app's rules name, so a rule only for groups shows up.
    """
    every = frozenset().union(*(r.groups for r in app.rules if r.groups))
    return sorted(group for group in every if rule_matches(app, tool, frozenset({group})))


def decide(
    snapshot: Snapshot,
    app: AppSnap | None,
    tool_name: str,
    groups: frozenset[str] | None = None,
) -> Decision:
    """May ``app`` (for a person in ``groups``) use the tool that apps see as ``tool_name``?"""
    tool = snapshot.tools.get(tool_name)
    if tool is None:
        return Decision(False, "unknown_tool")
    if app is None:
        return Decision(False, "not_allowed: unknown app")
    if not rule_matches(app, tool, groups):
        return Decision(
            False, f"not_allowed: no rule gives {app.name} {tool.original_name} on {tool.server}"
        )
    return Decision(True, "allowed")


def explain(snapshot: Snapshot, app_id, tool_name: str) -> list[dict[str, str | bool]]:
    """Each step of the decision in plain words, without calling anything."""
    steps: list[dict[str, str | bool]] = []

    def step(ok: bool, text: str) -> None:
        steps.append({"ok": ok, "text": text})

    app = snapshot.apps.get(app_id)
    step(app is not None, "The app is switched on" if app else "The app is switched off or unknown")
    tool = snapshot.tools.get(tool_name)
    if tool is None:
        step(False, f"No tool is called {tool_name}. Apps get 'Unknown tool'.")
        return steps
    step(True, f"{tool_name} is {tool.original_name} on the server {tool.server}")
    if app is None:
        return steps
    if rule_matches(app, tool):
        step(True, f"A rule gives {app.name} this tool")
    elif groups := groups_given(app, tool):
        # Allowed for some people only: not ok here, because Try it and app
        # keys carry no person, so they get 'Unknown tool' like everyone else.
        step(
            False,
            f"Only people in {'group' if len(groups) == 1 else 'groups'} "
            f"{', '.join(groups)} get {tool.original_name} through {app.name}. "
            "Calls without a person (app keys, Try it) get 'Unknown tool'.",
        )
    else:
        step(
            False,
            f"No rule gives {app.name} {tool.original_name} on {tool.server}. "
            "Apps get 'Unknown tool', the same as for a tool that doesn't exist.",
        )
        return steps
    texts = {
        "ok": (True, "An approved definition is offered by a working server copy"),
        "needs_review": (False, "The tool is waiting for approval"),
        "rejected": (False, "The tool's definition was rejected or its approval withdrawn"),
        "server_down": (False, f"No working copy of {tool.server}"),
        "sign_in_failed": (False, f"The gateway can't sign in to {tool.server}"),
        "blocked": (
            False,
            getattr(snapshot.servers.get(tool.server), "problem", None) or "The server is blocked",
        ),
    }
    ok, text = texts[tool.state]
    step(ok, text)
    return steps
