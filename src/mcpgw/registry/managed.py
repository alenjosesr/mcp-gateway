"""What an admin may still do to an entry that comes from a source's files.

Why this exists: ADR section 7, "Files and the UI don't fight". Entries from a
file are read-only in the UI, with one exception: **an admin can switch any
entry off**, and ``apply`` never switches it back on (it only switches on
what ``--prune`` switched off). So the admin may also switch it on again, but
only from their own ``off``: a ``pruned`` entry returns through the files.
Deleting is for pruned entries only; deleting one that is still in the files
would let the next ``apply`` create it again, switched on, past the admin's off.
An admin may also set a server's ``on_change``, because files can't choose
``accept`` (new tools approved unseen) themselves; see ``registry.apply``.
"""

from __future__ import annotations

#: The source of everything made in the UI.
UI_SOURCE = "ui"


def switch_problem(kind: str, row, state: str | None) -> str | None:
    """Why an admin may not give this entry ``state``, or ``None`` if they may."""
    if row.source == UI_SOURCE or state is None or state == "off":
        return None
    if state == "on" and row.state in ("on", "off"):
        return None
    if row.state == "pruned":
        return (
            f"This {kind} was removed from the files of {row.source}. Add it back there "
            "to switch it on."
        )
    return f"This {kind} comes from the files of {row.source}. Admins can only switch it off or on."


def delete_problem(kind: str, row) -> str | None:
    """Why an admin may not delete this entry, or ``None`` if they may."""
    if row.source == UI_SOURCE or row.state == "pruned":
        return None
    return (
        f"This {kind} is still in the files of {row.source}, and the next apply would "
        "create it again. Switch it off here, or remove it from the files and apply with --prune."
    )


def edit_problem(kind: str, row) -> str | None:
    """Why an admin may not change anything but the state, or ``None`` if they may."""
    if row.source == UI_SOURCE:
        return None
    return (
        f"This {kind} comes from the files of {row.source}; change it there. "
        "Admins can still switch it off."
    )
