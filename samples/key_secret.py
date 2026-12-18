"""Create the encryption key Secret in a dev cluster, once (deploy/overlays/dev).

Why this exists: compose runs ``mcpgw keygen`` into a shared volume (the
``keys`` service). In Kubernetes every copy mounts the key from a Secret, so
this Job makes one with a new random key, using the Job's own service account.
If the Secret exists it is left alone, like ``mcpgw keygen --output``: a new
key would make every stored secret unreadable.

Production creates the Secret itself (deploy/README.md); this is for kind and CI.
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

from mcpgw.crypto import Vault

ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
NAME = os.environ.get("KEY_SECRET_NAME", "mcp-gateway-key")


def main() -> None:
    """Create the Secret, or say that it already exists."""
    namespace = (ACCOUNT / "namespace").read_text().strip()
    body = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": NAME, "labels": {"app.kubernetes.io/part-of": "mcp-gateway"}},
        "stringData": {"encryption.key": Vault.new_key() + "\n"},
    }
    request = urllib.request.Request(
        f"https://kubernetes.default.svc/api/v1/namespaces/{namespace}/secrets",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {(ACCOUNT / 'token').read_text().strip()}",
            "Content-Type": "application/json",
        },
    )
    context = ssl.create_default_context(cafile=str(ACCOUNT / "ca.crt"))
    try:
        with urllib.request.urlopen(request, context=context, timeout=10):  # noqa: S310
            print(f"Created Secret {NAME} with a new encryption key.")
    except urllib.error.HTTPError as error:
        if error.code != 409:
            sys.exit(f"Couldn't create Secret {NAME}: {error.code} {error.read().decode()}")
        print(f"Secret {NAME} already exists; leaving it alone.")


if __name__ == "__main__":
    main()
