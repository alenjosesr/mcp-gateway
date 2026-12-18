"""Secret references in files: ``${env:NAME}`` and ``${file:path}`` (ADR section 18).

Why this exists: files live in Git, so a secret in a file is always a
reference. ``control`` reads it from its own environment or from
``MCPGW_SECRETS_DIR``, stores it encrypted like a secret typed into the UI,
and reads it again every minute, so a secret your platform replaces is picked
up without another ``apply``.

**One team can't read another team's secrets.** The source is fixed in the
admin key, and every reference must start with that source's name:

* ``${env:MCPGW_SECRET_SUPPORT_PLATFORM__TOKEN_SECRET}``: the variable starts
  with ``MCPGW_SECRET_`` plus the source in capitals with ``-`` as ``_``, plus
  ``__``. Source names never hold ``_`` and never two ``-`` in a row, so no
  source's prefix is the start of another's.
* ``${file:support-platform/token-secret}``: a relative path whose first part
  is the source. ``..`` is refused, and the file must really be inside the
  secrets folder after following links (``mcpgw.secret_files``, the same rules
  as token files and certificate files). Links inside the folder are the
  operator's, not the team's: a team only writes the name.

Other file names a file-managed sign-in holds (a token file, certificate
files) follow the same path rule (``check_path``): otherwise a team could send
another team's token file to its own server.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from pathlib import PurePosixPath

from sqlalchemy import select

from mcpgw import secret_files

log = logging.getLogger("mcpgw.secret_refs")
_REF = re.compile(r"^\$\{(env|file):([^}]*)\}$")
_ENV_NAME = re.compile(r"^[A-Z0-9_]+$")


class RefError(ValueError):
    """A reference is malformed, not allowed for this source, or can't be read."""


def env_prefix(source: str) -> str:
    """``support-platform`` → ``MCPGW_SECRET_SUPPORT_PLATFORM__``."""
    return f"MCPGW_SECRET_{source.upper().replace('-', '_')}__"


def is_ref(value: object) -> bool:
    """Whether a value looks like a reference at all (``${…}``)."""
    return isinstance(value, str) and value.strip().startswith("${")


def parse(value: str) -> tuple[str, str]:
    """``${env:NAME}`` → ``("env", "NAME")``. The whole value must be one reference."""
    match = _REF.match(value.strip()) if isinstance(value, str) else None
    if not match:
        raise RefError(
            "secrets in files must be a reference, ${env:NAME} or ${file:path}, and nothing else"
        )
    return match.group(1), match.group(2).strip()


def check_path(source: str, name: str) -> str:
    """A file name in the secrets folder that this source may use: ``<source>/…``."""
    try:
        secret_files.check_name(name)
    except ValueError as error:
        raise RefError(str(error)) from None
    path = PurePosixPath(name.strip())
    if path.is_absolute() or len(path.parts) < 2 or path.parts[0] != source:
        raise RefError(
            f"{name!r} must be a path inside the folder {source}/ of the secrets folder, "
            f"such as {source}/token"
        )
    return name.strip()


def check(source: str, value: str) -> tuple[str, str]:
    """Refuse a reference this source may not use. Returns ``(kind, name)``."""
    kind, name = parse(value)
    if kind == "env":
        prefix = env_prefix(source)
        if not _ENV_NAME.match(name) or not name.startswith(prefix) or name == prefix:
            raise RefError(
                f"the variable {name!r} must start with {prefix} (the source in capitals), "
                f"such as {prefix}TOKEN"
            )
    else:
        check_path(source, name)
    return kind, name


def resolve(value: str) -> str:
    """Read the secret a reference points to. The message never holds the secret."""
    kind, name = parse(value)
    if kind == "env":
        found = os.environ.get(name)
        if found is None or not found.strip():
            raise RefError(f"{name} is not set in the environment of control")
        return found
    try:
        return secret_files.read(name)
    except secret_files.SecretFileError as error:
        raise RefError(str(error)) from None


def resolve_all(refs: dict[str, str]) -> dict[str, str]:
    """Read every reference of one sign-in."""
    return {field: resolve(ref) for field, ref in refs.items()}


class SecretRefresher:
    """Reads the references of file-managed sign-ins again every ``interval``.

    A changed value is stored like a new secret typed into the UI: encrypted,
    tied to the sign-in's servers, and the old token is thrown away. A
    reference that can't be read keeps the stored value and logs a warning,
    once per new problem. Control copies share the work with ``SKIP LOCKED``.
    """

    def __init__(self, db, vault, interval_s: float = 60.0):
        self.db, self.vault, self.interval_s = db, vault, interval_s
        self._task: asyncio.Task | None = None
        self._problems: dict[str, str] = {}

    def start(self) -> None:
        """Start the loop."""
        self._task = asyncio.create_task(self._loop(), name="secret-refresh")

    async def stop(self) -> None:
        """Stop the loop."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.interval_s)
            try:
                await self.refresh()
            except Exception:
                log.exception("Reading secret references again failed")

    async def refresh(self) -> int:
        """One round. Returns how many sign-ins got a new secret."""
        from mcpgw.db.models import SignIn
        from mcpgw.registry.apply import secrets_changed
        from mcpgw.registry.changes import record
        from mcpgw.sign_in import store

        changed = 0
        async with self.db.session() as session, session.begin():
            rows = (
                await session.scalars(
                    select(SignIn)
                    .where(SignIn.secret_refs.is_not(None))
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for row in rows:
                try:
                    fresh = resolve_all(row.secret_refs or {})
                    if not secrets_changed(self.vault, row, fresh):
                        self._problems.pop(row.name, None)
                        continue
                    async with session.begin_nested():
                        await store.save(
                            session,
                            self.vault,
                            row=row,
                            name=row.name,
                            kind=row.type,
                            settings_in=row.settings,
                            secrets=fresh,
                            used_by=list(row.used_by or []),
                        )
                except (RefError, store.SignInProblem) as problem:
                    if self._problems.get(row.name) != str(problem):
                        self._problems[row.name] = str(problem)
                        log.warning("Kept the stored secret of %s: %s", row.name, problem)
                    continue
                self._problems.pop(row.name, None)
                await record(
                    session,
                    actor=f"source {row.source}",
                    action="refresh-secret",
                    kind="sign_in",
                    name=row.name,
                    after={"changed": sorted(fresh)},
                )
                changed += 1
        return changed
