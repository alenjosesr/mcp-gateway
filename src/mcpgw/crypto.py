"""Encryption of secrets and tokens at rest, and the ``Secret`` type that prints as ``***``.

Why this exists: the database must be safe to lose (ADR section 21). Every
secret and token is encrypted with ``MultiFernet`` from the ``cryptography``
library before it reaches Postgres, and the key lives in a file, never in the
database. ``MultiFernet`` gives key rotation for free: the first key encrypts,
every key decrypts.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

CHECK_PLAINTEXT = b"mcpgw-key-check-v1"


class Secret(str):
    """A string that hides itself in ``repr``, ``str`` formatting and logs.

    Use ``.reveal()`` at the one place the value must leave the process, such as
    an HTTP header. Everything else (logs, errors, API answers) sees ``***``.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "Secret('***')"

    def __str__(self) -> str:
        return "***"

    def __format__(self, spec: str) -> str:
        return "***"

    def reveal(self) -> str:
        """Return the real value. Call only where it is sent to its destination."""
        return str.__str__(self)


class KeyError_(Exception):
    """The encryption key file is missing, empty, malformed, or doesn't match the database."""


class Vault:
    """Encrypt and decrypt values with the keys from ``MCPGW_ENCRYPTION_KEYS_FILE``."""

    def __init__(self, keys: list[bytes]):
        if not keys:
            raise KeyError_("the encryption key file has no keys")
        try:
            self._fernet = MultiFernet([Fernet(k) for k in keys])
        except ValueError as error:
            raise KeyError_(f"an encryption key is not a valid Fernet key: {error}") from None
        self._keys = keys

    @classmethod
    def from_file(cls, path: Path) -> Vault:
        """Read one key per line. Blank lines and ``#`` comments are ignored."""
        try:
            text = path.read_text()
        except OSError as error:
            raise KeyError_(f"can't read the encryption key file {path}: {error}") from None
        keys = [
            line.strip().encode()
            for line in text.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        return cls(keys)

    @staticmethod
    def new_key() -> str:
        """Create a fresh random key, for ``mcpgw keygen`` and the local setup."""
        return Fernet.generate_key().decode()

    def derive(self, purpose: str) -> list[bytes]:
        """A 32-byte key per configured key, for another purpose, in the same order.

        Used for the MCP request state that all gateway copies must be able to
        read (a question in the middle of a call can reach any copy). Deriving
        it means there is still only one key file to manage and rotate.
        """
        return [
            HKDF(
                algorithm=hashes.SHA256(), length=32, salt=None, info=f"mcpgw:{purpose}".encode()
            ).derive(base64.urlsafe_b64decode(k))
            for k in self._keys
        ]

    def encrypt(self, data: bytes) -> bytes:
        """Encrypt with the first key."""
        return self._fernet.encrypt(data)

    def decrypt(self, token: bytes) -> bytes:
        """Decrypt with any key. Raises ``KeyError_`` if no key fits."""
        try:
            return self._fernet.decrypt(token)
        except InvalidToken:
            raise KeyError_("a stored value can't be decrypted with the configured keys") from None

    def rotate(self, token: bytes) -> bytes:
        """Re-encrypt a value with the first key (used by ``mcpgw rotate-key``)."""
        return self._fernet.rotate(token)

    def encrypt_json(self, value: Any) -> bytes:
        """Encrypt a JSON-serialisable value."""
        return self.encrypt(json.dumps(value, separators=(",", ":")).encode())

    def decrypt_json(self, token: bytes) -> Any:
        """Decrypt a value written by ``encrypt_json``."""
        return json.loads(self.decrypt(token))

    def check_value(self) -> bytes:
        """The known value stored in ``installation`` to prove the key is right at start."""
        return self.encrypt(CHECK_PLAINTEXT)

    def verify_check_value(self, stored: bytes) -> None:
        """Stop early with a clear message if the key doesn't match this database."""
        try:
            ok = self._fernet.decrypt(stored) == CHECK_PLAINTEXT
        except InvalidToken:
            ok = False
        if not ok:
            raise KeyError_(
                "The encryption key does not match this database. Check "
                "MCPGW_ENCRYPTION_KEYS_FILE: during a key change the old key must stay in "
                "the file until `mcpgw rotate-key` has finished."
            )


def new_token(prefix: str = "", nbytes: int = 32) -> str:
    """A random URL-safe token, used for app keys, session ids and one-time links."""
    return prefix + secrets.token_urlsafe(nbytes)


def token_hash(token: str) -> str:
    """SHA-256 of a high-entropy token. Enough for random keys, which can't be guessed."""
    return hashlib.sha256(token.encode()).hexdigest()


def hash_password(password: str) -> str:
    """Hash a password with scrypt (stdlib ``hashlib``), with a random salt."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Check a password against ``hash_password`` output in constant time."""
    try:
        _, n, r, p, salt, digest = stored.split("$")
        actual = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32
        )
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(actual.hex(), digest)
