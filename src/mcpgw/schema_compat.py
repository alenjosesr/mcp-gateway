"""Would a new input schema refuse inputs the old one accepted?

Why this exists: ADR section 12, "Approving before a release". Apps may keep
the old tool list for a while after a rollout, so a new definition that
refuses the old inputs breaks them. The approval screen warns about it.

Deliberately small and conservative. It reports only what it can tell for
sure from plain JSON Schema, walking ``properties`` and ``items``:

* a property that was removed;
* a field that is newly required;
* a narrower type (``["string", "null"]`` → ``"string"``, ``number`` →
  ``integer``, or a type where there was none);
* a narrower ``enum`` (values removed, or an ``enum`` where there was none),
  or a new or changed ``const``;
* ``additionalProperties: false`` where other properties were accepted.

It doesn't look into ``anyOf``, ``oneOf``, ``allOf``, ``not`` or ``$ref``, nor
at limits such as ``minimum``, ``maxLength`` or ``pattern``. A node that uses
any of the first group is skipped, so the check never warns without reason;
the reviewer still sees the full word-level diff.
"""

from __future__ import annotations

import json
from typing import Any

_COMBINERS = ("anyOf", "oneOf", "allOf", "not", "$ref")


def _accepted(schema: dict) -> set[str] | None:
    """The JSON types a schema node accepts; ``None`` for any."""
    kind = schema.get("type")
    if kind is None:
        return None
    kinds = {kind} if isinstance(kind, str) else set(kind)
    if "number" in kinds:
        kinds.add("integer")  # every integer is a number
    return kinds


def _show(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def refused_inputs(old: dict | None, new: dict | None) -> list[str]:
    """Plain sentences, one per way the new schema may refuse what the old one took.

    Without both schemas there is nothing to compare.
    """
    out: list[str] = []
    if old is not None and new is not None:
        _compare(old, new, "", out)
    return out


def _compare(old: Any, new: Any, path: str, out: list[str]) -> None:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return
    if any(k in old or k in new for k in _COMBINERS):
        return
    where = path or "the input"
    old_types, new_types = _accepted(old), _accepted(new)
    if new_types is not None:
        lost = {"any type"} if old_types is None else old_types - new_types
        if "number" in lost:
            lost.discard("integer")  # "no longer accepts number" says it
        if lost:
            out.append(f"{where} no longer accepts {', '.join(sorted(lost))}")
    if "enum" in new:
        if "enum" not in old:
            out.append(f"{where} now accepts only {', '.join(map(_show, new['enum']))}")
        elif removed := [v for v in old["enum"] if v not in new["enum"]]:
            out.append(f"{where} no longer accepts {', '.join(map(_show, removed))}")
    if "const" in new and old.get("const", object()) != new["const"]:
        out.append(f"{where} now accepts only {_show(new['const'])}")
    old_props = old.get("properties") or {}
    new_props = new.get("properties") or {}
    for name in sorted(old_props):
        child = f"{path}.{name}" if path else name
        if name not in new_props:
            out.append(f"the property {child} was removed; apps that still send it may be refused")
        else:
            _compare(old_props[name], new_props[name], child, out)
    for name in sorted(set(new.get("required") or []) - set(old.get("required") or [])):
        child = f"{path}.{name}" if path else name
        out.append(f"{child} is now required")
    if new.get("additionalProperties") is False and old.get("additionalProperties") is not False:
        out.append(f"{where} no longer accepts properties it doesn't name")
    if "items" in old and "items" in new:
        _compare(old["items"], new["items"], f"{path}[]" if path else "[]", out)
