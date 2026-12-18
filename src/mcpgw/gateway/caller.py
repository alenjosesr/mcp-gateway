"""Who is calling, as the token checks on ``/mcp`` left it in FastMCP's access token.

Why this exists: the rule check, the call log and the instructions all need
the same three facts, and they must read them the same way. App keys carry
only the app. Company tokens may also carry a person and the person's groups
(``gateway.server.CallerVerifier``); a token without a person has no groups,
so a rule with groups can never match it.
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


def who(token: AccessToken | None) -> Who:
    """Read the caller from an access token our verifiers made."""
    if token is None or "app_id" not in token.claims:
        return Who(None)
    person = token.claims.get("person")
    if not person:
        return Who(uuid.UUID(token.claims["app_id"]))
    return Who(
        uuid.UUID(token.claims["app_id"]), person, frozenset(token.claims.get("groups") or ())
    )
