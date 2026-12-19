"""Print the admin API's OpenAPI description, built in-process, with no server.

The UI's types (``ui/src/api/schema.d.ts``) are generated from it, and CI checks
that they still match (``scripts/check-api-types.sh``). The app is built with
throwaway settings: nothing connects to a database, and the description
doesn't depend on them (every API router is included when the copy runs
control, which ``role=all`` does).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path


def build_openapi() -> dict:
    """Build the app with throwaway settings and return its OpenAPI description."""
    with tempfile.TemporaryDirectory() as tmp:
        from mcpgw.crypto import Vault

        keys = Path(tmp) / "keys"
        keys.write_text(Vault.new_key() + "\n")
        # Only the settings this needs; an MCPGW_ variable from the caller's shell
        # could otherwise switch routes on or off.
        for name in [n for n in os.environ if n.startswith("MCPGW_")]:
            del os.environ[name]
        from mcpgw.app import create_app
        from mcpgw.settings import Settings

        settings = Settings(
            database_url="postgresql://openapi:unused@127.0.0.1:1/openapi",
            encryption_keys_file=keys,
            role="all",
            local_setup=True,
        )
        return create_app(settings).openapi()


def main() -> None:
    """Print the OpenAPI JSON on stdout."""
    json.dump(build_openapi(), sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
