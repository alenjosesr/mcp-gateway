"""End-to-end fixtures: the real compose stack (images, Podman networking, volumes).

Start it with ``make e2e`` (or ``make up-e2e`` and then ``pytest -m e2e``). The
stack runs both gateway copies (``--profile ha``) and the samples with test hooks.

The same tests run against Kubernetes (deploy/overlays/dev, the ``kind`` job in
CI), where gateway and control are separate pods reached by port-forwards:

* ``MCPGW_E2E_URL`` and ``MCPGW_E2E_URL_2``: two gateway copies (``/mcp``);
* ``MCPGW_E2E_API_URL``: the admin API, if it isn't on the first copy;
* ``MCPGW_E2E_COPIES``: the names of the two copies, comma separated;
* ``MCPGW_E2E_EXEC``: the prefix that runs a command in one of the stack's
  containers (``kubectl exec deploy/control --``), instead of
  ``$MCPGW_COMPOSE exec -T gateway``. Setting it means "not compose".
"""

from __future__ import annotations

import os
import re
import subprocess

import httpx2
import pytest

from tests.helpers import PASSWORD, wait_http

BASE = os.environ.get("MCPGW_E2E_URL", "http://localhost:18080")
BASE_2 = os.environ.get("MCPGW_E2E_URL_2", "http://localhost:18082")
API = os.environ.get("MCPGW_E2E_API_URL", BASE)
TOKENS = os.environ.get("MCPGW_E2E_TOKENS", "http://127.0.0.1:19000")
COMPOSE = os.environ.get("MCPGW_COMPOSE", "podman compose").split()
COPIES = set(os.environ.get("MCPGW_E2E_COPIES", "gateway-1,gateway-2").split(","))
EXEC = os.environ.get("MCPGW_E2E_EXEC", "").split()
#: Skips a test that inspects compose containers, when the stack is something else.
compose_only = pytest.mark.skipif(bool(EXEC), reason="inspects compose containers")


def compose(*args: str) -> str:
    """Run a compose command and return its output."""
    out = subprocess.run([*COMPOSE, *args], capture_output=True, text=True, check=True)
    return out.stdout


def exec_in_stack(*command: str) -> str:
    """Run a command in a container of the stack's image and return its output."""
    prefix = EXEC or [*COMPOSE, "exec", "-T", "gateway"]
    out = subprocess.run([*prefix, *command], capture_output=True, text=True, check=True)
    return out.stdout


@pytest.fixture(scope="session")
def e2e_admin():
    """An admin session against the stack, setting the password on first use."""
    try:
        wait_http(f"{API}/readyz", timeout=60)
    except TimeoutError:
        pytest.skip(f"no stack at {API}; run `make e2e`")
    client = httpx2.Client(base_url=API, headers={"x-mcpgw-csrf": "1"}, timeout=30)
    state = client.get("/api/auth/state").json()
    if state["setup_needed"]:
        link = exec_in_stack("mcpgw", "admin-link")
        token = re.search(r"token=([A-Za-z0-9_\-]+)", link).group(1)
        client.post("/api/auth/setup", json={"token": token, "password": PASSWORD})
    else:
        r = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
        r.raise_for_status()
    yield client
    client.close()
