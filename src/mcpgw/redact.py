"""Replace every credential we sent with ``***`` before text leaves the gateway.

Why this exists: servers echo headers in error messages, and token services put
the client secret in their error pages. ADR section 21 requires that a secret
never appears in results, errors, UI messages or logs. The ``Secret`` type
covers our own formatting; this covers text that comes back from outside.
"""

from __future__ import annotations

import base64
from collections.abc import Iterable
from typing import Any

MASK = "***"
_MIN_LEN = 4  # shorter values would mask ordinary words


def _variants(value: str) -> set[str]:
    """The value itself and the encodings a server is likely to echo it in."""
    out = {value}
    out.add(base64.b64encode(value.encode()).decode())
    return {v for v in out if len(v) >= _MIN_LEN}


class Redactor:
    """Masks a known set of secret values in strings and nested structures."""

    def __init__(self, secrets: Iterable[str] = ()):
        found: set[str] = set()
        for s in secrets:
            if s:
                found |= _variants(s)
        # Longest first, so a secret that contains another is masked whole.
        self._values = sorted(found, key=len, reverse=True)

    def __bool__(self) -> bool:
        return bool(self._values)

    def text(self, value: str) -> str:
        """Mask secrets inside one string."""
        for secret in self._values:
            if secret in value:
                value = value.replace(secret, MASK)
        return value

    def contains(self, value: Any) -> bool:
        """Whether a secret appears anywhere in ``value``: strings, dict keys and values, lists.

        For text that can't be masked without changing what it means, such as
        the property names of a question's schema: then it isn't passed on at all.
        """
        if not self._values:
            return False
        if isinstance(value, dict):
            return any(self.contains(k) or self.contains(v) for k, v in value.items())
        if isinstance(value, list | tuple):
            return any(self.contains(v) for v in value)
        text = value if isinstance(value, str) else str(value)
        return any(secret in text for secret in self._values)

    def deep(self, value: Any) -> Any:
        """Mask secrets in strings inside dicts, lists and tuples."""
        if not self._values:
            return value
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {k: self.deep(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return type(value)(self.deep(v) for v in value)
        return value
