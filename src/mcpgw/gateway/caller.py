"""Who is calling, as the token checks on ``/mcp`` left it in FastMCP's access token.

Why this exists: the rule check, the call log and the instructions all need
the same three facts, and they must read them the same way. App keys carry
only the app. Company tokens may also carry a person and the person's groups
(``gateway.server.CallerVerifier``); a token without a person has no groups,
so a rule with groups can never match it.

A run from the console's Try it page (``mcpgw.api.try_run``) is the selected
app, with the admin who ran it as the person, ``via="try_it"``, and a call ID
chosen up front so the page can link to the call log row. Its token never comes
from outside the process: only the in-process client can set these claims.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastmcp.server.auth import AccessToken


@dataclass(frozen=True)
class Who:
    """The app, and the person and groups behind a company token (``None`` without one)."""

    app_id: uuid.UUID | None
    person: str | None = None
    groups: frozenset[str] | None = None
    #: ``try_it`` for a run from the console, ``None`` for an app's own call.
    via: str | None = None
    #: The call log ID to use, for a run from the console.
    call_id: uuid.UUID | None = None


def who(token: AccessToken | None) -> Who:
    """Read the caller from an access token our verifiers made."""
    if token is None or "app_id" not in token.claims:
        return Who(None)
    app_id = uuid.UUID(token.claims["app_id"])
    via = token.claims.get("via")
    call_id = uuid.UUID(token.claims["call_id"]) if token.claims.get("call_id") else None
    person = token.claims.get("person")
    if not person:
        return Who(app_id, via=via, call_id=call_id)
    return Who(app_id, person, frozenset(token.claims.get("groups") or ()), via, call_id)
