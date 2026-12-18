"""What an app is told when a call is refused (ADR section 6).

Why this exists: FastMCP's own timeout text asks the model to retry, which can
create a second ticket. These texts are ours. "Unknown tool" is the same for a
tool that doesn't exist and a tool the app may not use, so an app can't find
hidden tools by guessing names.
"""

from __future__ import annotations


class Refused(Exception):
    """A call that won't go through. ``code`` goes to the log, ``text`` to the app."""

    def __init__(self, code: str, text: str, detail: str | None = None):
        super().__init__(text)
        self.code = code
        self.text = text
        self.detail = detail


def unknown(tool: str) -> Refused:
    """The same answer for "doesn't exist" and "not allowed"."""
    return Refused("unknown_tool", f"Unknown tool: {tool!r}")


def needs_review(tool: str) -> Refused:
    """Allowed, but its definition is waiting for approval."""
    return Refused("needs_review", f"{tool} is not available right now")


def server_down(server: str, detail: str | None) -> Refused:
    """Allowed, but no working server copy."""
    return Refused("server_down", f"{server} is not available right now", detail)


def sign_in_failed(server: str, detail: str | None) -> Refused:
    """Allowed, but the gateway can't sign in to the server. Same text as ``server_down``."""
    return Refused("sign_in_failed", f"{server} is not available right now", detail)


def blocked(server: str, detail: str | None) -> Refused:
    """The server's address or sign-in needs an admin. Same text as ``server_down``."""
    return Refused("blocked", f"{server} is not available right now", detail)


def limited(retry_after: float) -> Refused:
    """Over a limit."""
    return Refused("limited", f"Too many calls, try again in {max(1, round(retry_after))} s")


def stale() -> Refused:
    """The gateway has had no database for too long."""
    return Refused("stale", "The gateway is not available right now")


def timeout(server: str) -> Refused:
    """The server didn't answer in time. Never retried: the action may have happened."""
    return Refused(
        "timeout",
        f"{server} did not answer in time. The action may have happened. "
        "Check before repeating it.",
    )


def size_text(size: int) -> str:
    """A byte count as people read it: ``1 MB``, ``64 KB``."""
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.3g} MB"
    return f"{size / 1024:.3g} KB"


def too_large(server: str, limit: int) -> Refused:
    """The server's result passed ``MCPGW_MAX_RESULT_BYTES``. Never retried: the work is done."""
    return Refused(
        "too_large",
        f"The result from {server} was larger than the gateway allows ({size_text(limit)}). "
        "Ask for less, e.g. a narrower search.",
        f"more than {limit} bytes",
    )


def bad_encoding(server: str, encoding: str) -> Refused:
    """The server compressed its answer though we asked it not to. Refused unread, never retried."""
    return Refused(
        "bad_encoding",
        f"{server} answered in a form the gateway doesn't accept (compressed). "
        "An admin must check the server.",
        f"Content-Encoding: {encoding}",
    )
