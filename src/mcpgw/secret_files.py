"""Files the platform puts in ``MCPGW_SECRETS_DIR``: token files and client certificates.

Why this exists: on Kubernetes and OpenShift the platform hands out secrets as
files and replaces them while the gateway runs (a projected service account
token is renewed every hour, cert-manager renews certificates). The gateway
reads them from one folder only (ADR section 18): "File paths, including
certificates and token files, must stay inside the folder, also after
following links."

* A name is relative to the folder, or an absolute path inside it. ``..`` is
  refused outright.
* The real path, after following every symbolic link, must be inside the real
  folder. Kubernetes mounts a secret as ``token -> ..data/token`` and
  ``..data -> ..2026_12_19_10_00_00.1234``, all inside the folder, so that
  works; a link that leads out of the folder doesn't.
* Each use looks at the file again (``stat``, a few system calls), so a
  replaced file is used at once. Its contents are read only when the real
  path, inode, size or modification time changed, never on every call.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Set at start from ``MCPGW_SECRETS_DIR`` (``use_folder``).
_FOLDER = Path("/run/secrets/mcpgw")
#: A token or a certificate chain is a few KB. Anything bigger is a mistake.
MAX_BYTES = 64 * 1024
#: name -> (what the file looked like, its text)
_CACHE: dict[str, tuple[tuple, str]] = {}


class SecretFileError(ValueError):
    """The file can't be used. The message says why, without its contents."""


def use_folder(folder: Path) -> None:
    """Read secret files from ``folder`` from now on (called at start, and by tests)."""
    global _FOLDER
    _FOLDER = Path(folder)
    _CACHE.clear()


def folder() -> Path:
    """The folder secret files must be in."""
    return _FOLDER


def check_name(name: str) -> str:
    """Refuse names that can't be right whatever the folder holds. Used by the settings models.

    Where the name really leads is checked on every use (``resolve``), because
    links in the folder can change after the sign-in was saved.
    """
    if not name or not name.strip():
        raise ValueError("enter a file name inside the secrets folder")
    name = name.strip()
    if ".." in Path(name).parts:
        raise ValueError(f"{name!r} must not contain '..': files must stay inside the folder")
    if any(ord(c) < 32 for c in name):
        raise ValueError("the file name must not contain control characters")
    return name


def resolve(name: str) -> Path:
    """The real path of ``name``, or ``SecretFileError`` unless it is a file inside the folder."""
    try:
        check_name(name)
    except ValueError as error:
        raise SecretFileError(str(error)) from None
    try:
        root = _FOLDER.resolve(strict=True)
    except OSError:
        raise SecretFileError(f"the secrets folder {_FOLDER} doesn't exist") from None
    candidate = Path(name) if Path(name).is_absolute() else _FOLDER / name
    if not (candidate.is_relative_to(_FOLDER) or candidate.is_relative_to(root)):
        raise SecretFileError(f"{name} is outside the secrets folder {_FOLDER}")
    try:
        real = candidate.resolve(strict=True)
    except FileNotFoundError:
        raise SecretFileError(f"{name} doesn't exist in the secrets folder {_FOLDER}") from None
    except (OSError, RuntimeError):  # RuntimeError: a loop of links
        raise SecretFileError(f"{name} can't be opened in the secrets folder {_FOLDER}") from None
    if not real.is_relative_to(root):
        raise SecretFileError(f"{name} leads outside the secrets folder {_FOLDER}")
    if not real.is_file():
        raise SecretFileError(f"{name} is not a file")
    return real


def read(name: str) -> str:
    """The text of a secret file, read again only when the file changed.

    Tried twice: Kubernetes switches ``..data`` and then deletes the old
    folder, so a read that falls in between fails once and works right after.
    """
    try:
        return _read(name)
    except SecretFileError:
        return _read(name)


def _read(name: str) -> str:
    real = resolve(name)
    try:
        info = real.stat()
        seen = (real, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        cached = _CACHE.get(name)
        if cached and cached[0] == seen:
            return cached[1]
        if info.st_size > MAX_BYTES:
            raise SecretFileError(f"{name} is larger than {MAX_BYTES // 1024} KB")
        # O_NOFOLLOW: the real path has no links left; if one appeared since, refuse it.
        fd = os.open(real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as file:
            opened = os.fstat(file.fileno())
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                # A folder on the way was swapped since resolve(): don't trust what we opened.
                raise SecretFileError(f"{name} changed while it was read; try again")
            data = file.read(MAX_BYTES + 1)
    except OSError:
        raise SecretFileError(f"{name} can't be read") from None
    if len(data) > MAX_BYTES:
        raise SecretFileError(f"{name} is larger than {MAX_BYTES // 1024} KB")
    try:
        text = data.decode()
    except UnicodeDecodeError:
        raise SecretFileError(f"{name} is not text") from None
    _CACHE[name] = (seen, text)
    return text
