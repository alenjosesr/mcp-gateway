"""Server names and the tool names apps see.

Why this exists: an app sees ``{server}_{tool}`` (ADR section 6). Server names
can't contain ``_``, so the first ``_`` always marks where the server name ends
and two servers can never produce the same tool name.
"""

from __future__ import annotations

import re

SERVER_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")  # apps and sign-ins follow the same rule
MAX_TOOL_NAME = 64
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


def check_name(kind: str, name: str) -> str:
    """Return the name if valid, otherwise raise ``ValueError`` with a fix-it message."""
    if not 1 <= len(name) <= 40 or not NAME.match(name):
        raise ValueError(
            f"{kind} names use lowercase letters, digits and single '-', up to 40 characters "
            f"(found {name!r})"
        )
    return name


def exposed_tool_name(server: str, tool: str) -> str:
    """``tickets`` + ``get.ticket`` → ``tickets_get_ticket``. Unsafe characters become ``_``."""
    return f"{server}_{_UNSAFE.sub('_', tool)}"


def name_problem(name: str, taken: set[str], server: str | None = None) -> str | None:
    """Why an exposed name can't be used, or ``None`` if it can.

    With ``server``, the name must also start with ``{server}_``: the first ``_``
    marks where the server name ends, so two servers can never clash.
    """
    if server is not None and (not name.startswith(f"{server}_") or name == f"{server}_"):
        return f"must start with {server}_ and name the tool after it"
    if len(name) > MAX_TOOL_NAME:
        return f"is {len(name)} characters long, the limit is {MAX_TOOL_NAME}"
    if name in taken:
        return "is already used by another tool of this server"
    return None
