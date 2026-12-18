"""Tool fingerprints, hidden characters, and which definition is current.

Why this exists: a model decides what to do from a tool's description, so a
changed description is held back until a person approves it (ADR section 12).
These are pure functions; ``health.py`` records what servers offer and the
snapshot loader uses ``choose_current`` to decide what apps see.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

#: The fields a fingerprint covers, in MCP wire names. We pass on only these.
FINGERPRINT_FIELDS = ("name", "title", "description", "inputSchema", "outputSchema", "annotations")

_EPOCH = datetime.min.replace(tzinfo=UTC)


def definition_from_tool(tool: Any) -> dict[str, Any]:
    """Keep only the fingerprinted fields of an MCP ``Tool``, in wire names."""
    data = tool.model_dump(by_alias=True, exclude_none=True, mode="json")
    return {k: data[k] for k in FINGERPRINT_FIELDS if k in data}


def fingerprint(definition: dict[str, Any], fields: Iterable[str] = FINGERPRINT_FIELDS) -> str:
    """SHA-256 over the canonical JSON of the given fields.

    An approved definition keeps being compared on the fields it was approved
    with, so adding a field in a later release never sends every tool back to
    review.
    """
    chosen = {k: definition.get(k) for k in sorted(fields) if definition.get(k) is not None}
    canonical = json.dumps(chosen, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def hidden_characters(definition: dict[str, Any]) -> list[dict[str, str]]:
    """Invisible and direction-changing characters, which can hide text from a reviewer."""
    found: list[dict[str, str]] = []

    def walk(value: Any, path: str) -> None:
        if isinstance(value, str):
            for ch in value:
                category = unicodedata.category(ch)
                invisible = category in ("Cf", "Co", "Cs", "Cn") or (
                    category == "Cc" and ch not in "\n\t\r"
                )
                if invisible or 0xE0000 <= ord(ch) <= 0xE007F:
                    found.append(
                        {
                            "where": path,
                            "code": f"U+{ord(ch):04X}",
                            "name": unicodedata.name(ch, "UNNAMED"),
                        }
                    )
        elif isinstance(value, dict):
            for k, v in value.items():
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                walk(v, f"{path}[{i}]")

    walk(definition, "")
    return found


def may_change_data(definition: dict[str, Any]) -> bool:
    """True unless the server says the tool is read-only. The UI marks such tools."""
    hints = definition.get("annotations") or {}
    if hints.get("readOnlyHint") is True:
        return False
    return True


def is_destructive(definition: dict[str, Any]) -> bool:
    """The server says this tool may delete or overwrite data (or says nothing)."""
    hints = definition.get("annotations") or {}
    if hints.get("readOnlyHint") is True:
        return False
    return hints.get("destructiveHint", True) is not False


@dataclass(frozen=True)
class Offer:
    """One stored definition of a tool, and the working copies that offer it now."""

    definition_id: Any
    state: str
    decided_at: datetime | None
    working_copies: frozenset


def choose_current(offers: Iterable[Offer]) -> Offer | None:
    """The approved definition offered by the most working copies; on a tie, the newest approval.

    That one rule covers new tools, changed descriptions, partial rollouts and
    rollbacks (ADR section 12).
    """
    candidates = [o for o in offers if o.state == "approved" and o.working_copies]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda o: (len(o.working_copies), o.decided_at or _EPOCH),
    )
