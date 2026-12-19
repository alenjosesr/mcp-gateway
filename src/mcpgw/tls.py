"""TLS for connections to servers: whom we trust, and who we are (client certificates).

Why this exists: a sign-in can name a company certificate authority (release 1)
and, from release 2, a client certificate for servers that check who connects
(mTLS, ADR section 8). Both end up in one ``ssl.SSLContext``. ``TLS`` is
hashable, so the context is built once per combination, and the connection
pools (``mcpgw.connections``) are keyed by it: two servers with different
client certificates never share a connection.

Python's ``ssl`` module loads a certificate and key only from files. The key is
written to a private temporary folder *encrypted* with a one-time password and
deleted right after loading, so the plain key never touches the disk.
"""

from __future__ import annotations

import secrets
import ssl
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization


@dataclass(frozen=True)
class TLS:
    """The company authority and the client certificate of one sign-in, as PEM text."""

    ca_pem: str | None = None
    cert_pem: str | None = None
    key_pem: str | None = field(default=None, repr=False)

    def context(self) -> ssl.SSLContext | bool:
        """The SSL context for this combination (built once, then cached)."""
        return ssl_context(self.ca_pem, self.cert_pem, self.key_pem)


@lru_cache(maxsize=64)
def ssl_context(
    ca_pem: str | None, cert_pem: str | None = None, key_pem: str | None = None
) -> ssl.SSLContext | bool:
    """System trust, plus the company authority and the client certificate if given."""
    if not ca_pem and not cert_pem:
        return True
    context = ssl.create_default_context()
    if ca_pem:
        context.load_verify_locations(cadata=ca_pem)
    if cert_pem and key_pem:
        _load_client_certificate(context, cert_pem, key_pem)
    return context


def _load_client_certificate(context: ssl.SSLContext, cert_pem: str, key_pem: str) -> None:
    key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    password = secrets.token_bytes(32)
    sealed = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(password),
    )
    # Needs a writable /tmp, also with a read-only root filesystem: an emptyDir
    # in deploy/base/gateway.yaml and control.yaml, and a tmpfs in compose.yaml
    # (tests/unit/test_deploy.py checks both). Without it every mTLS call fails.
    with tempfile.TemporaryDirectory(prefix="mcpgw-tls-") as folder:
        cert_file, key_file = Path(folder, "cert.pem"), Path(folder, "key.pem")
        cert_file.write_text(cert_pem)
        key_file.write_bytes(sealed)
        context.load_cert_chain(cert_file, key_file, password=password)


def check_client_certificate(cert_pem: str, key_pem: str | None = None) -> None:
    """Raise ``ValueError`` with a readable message unless the certificate (and key) can be used.

    Checked on save, so a pasted certificate without its key, or a key that
    belongs to another certificate, is reported before any server sees it.
    """
    try:
        certs = x509.load_pem_x509_certificates(cert_pem.encode())
    except ValueError:
        raise ValueError(
            "the client certificate is not PEM text (-----BEGIN CERTIFICATE-----)"
        ) from None
    if key_pem is None:
        return
    try:
        key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    except (ValueError, TypeError):
        raise ValueError(
            "the client key is not an unencrypted PEM private key (-----BEGIN PRIVATE KEY-----)"
        ) from None
    if key.public_key() != certs[0].public_key():
        raise ValueError("the client key doesn't belong to the client certificate")
