"""End-to-end fixtures: the real compose stack (images, Podman networking, volumes).

Start it with ``make e2e`` (or ``make up-e2e`` and then ``pytest -m e2e``). The
stack runs both gateway copies (``--profile ha``) and the samples with test hooks.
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
TOKENS = os.environ.get("MCPGW_E2E_TOKENS", "http://127.0.0.1:19000")
COMPOSE = os.environ.get("MCPGW_COMPOSE", "podman compose").split()


def compose(*args: str) -> str:
    """Run a compose command and return its output."""
    out = subprocess.run([*COMPOSE, *args], capture_output=True, text=True, check=True)
    return out.stdout


@pytest.fixture(scope="session")
def e2e_admin():
    """An admin session against the compose stack, setting the password on first use."""
    try:
        wait_http(f"{BASE}/readyz", timeout=60)
    except TimeoutError:
        pytest.skip(f"no compose stack at {BASE}; run `make e2e`")
    client = httpx2.Client(base_url=BASE, headers={"x-mcpgw-csrf": "1"}, timeout=30)
    state = client.get("/api/auth/state").json()
    if state["setup_needed"]:
        link = compose("exec", "-T", "gateway", "mcpgw", "admin-link")
        token = re.search(r"token=([A-Za-z0-9_\-]+)", link).group(1)
        client.post("/api/auth/setup", json={"token": token, "password": PASSWORD})
    else:
        r = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
        r.raise_for_status()
    yield client
    client.close()
