"""The ADR's section 5 path through the API, against the stack and both gateway copies.

This proves the parts unit and integration tests can't: the built image, the
read-only file system, the key volume, container networking with service names,
and the sample servers inside their own containers. The stack is compose
(``make e2e``) or Kubernetes (deploy/overlays/dev, see conftest.py).
"""

from __future__ import annotations

import os
import subprocess
import time

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from tests.e2e.conftest import BASE, BASE_2, COPIES, TOKENS, compose, compose_only, exec_in_stack
from tests.helpers import eventually

pytestmark = pytest.mark.e2e


def _samples(admin) -> dict:
    return {s["name"]: s for s in admin.get("/api/overview").json()["samples"]}


@pytest.mark.asyncio(loop_scope="session")
async def test_section_5_path(e2e_admin):
    admin = e2e_admin
    samples = _samples(admin)
    assert set(samples) == {"tickets", "docs"}, "the form must offer both samples"
    for name in ("tickets", "docs"):
        if admin.get(f"/api/servers/{name}").status_code == 404:
            r = admin.post("/api/servers", json=samples[name])
            assert r.status_code == 201, r.text
        test = admin.post(f"/api/servers/{name}/test").json()
        assert test["ok"], test
        texts = " / ".join(s["text"] for s in test["steps"])
        if name == "tickets":
            assert "Got a token from tokens" in texts
    for item in admin.get("/api/approvals").json():
        admin.post(f"/api/approvals/{item['id']}/approve", json={})
    for name in ("tickets", "docs"):
        assert admin.patch(f"/api/servers/{name}", json={"state": "on"}).status_code == 200
    app_name = f"e2e-{int(time.time())}"
    r = admin.post(
        "/api/apps",
        json={
            "name": app_name,
            "rules": [
                {"server": "tickets", "tools": ["search_tickets", "get_ticket"]},
                {"server": "docs", "tools": "all-approved"},
            ],
        },
    )
    assert r.status_code == 201, r.text
    created = r.json()
    key = created["key"]
    assert "claude mcp add --transport http gateway" in created["connect"]["claude_code"]

    async def call(base):
        async with Client(f"{base}/mcp", auth=key) as c:
            names = {t.name for t in await c.list_tools()}
            assert "tickets_delete_ticket" not in names
            got = await c.call_tool("tickets_get_ticket", {"number": 1})
            page = await c.call_tool("docs_get_page", {"name": "vpn"})
            return got.data["number"] == 1 and "VPN" in page.data

    await eventually(lambda: call(BASE), timeout=15)
    await eventually(lambda: call(BASE_2), timeout=15)

    async def connected():
        return admin.get(f"/api/apps/{app_name}").json()["connected"]

    await eventually(connected, timeout=10)

    async def in_activity():
        rows = admin.get("/api/activity/calls", params={"app": app_name}).json()["items"]
        return {r["gateway_copy"] for r in rows} >= COPIES

    await eventually(in_activity, timeout=10)
    async with Client(f"{BASE_2}/mcp", auth=key) as c:
        with pytest.raises(ToolError, match="Unknown tool"):
            await c.call_tool("tickets_delete_ticket", {"number": 1})
    overview = admin.get("/api/overview").json()
    assert {g["id"] for g in overview["gateways"]} >= COPIES
    assert all(overview["checklist"].values())


@pytest.mark.asyncio(loop_scope="session")
async def test_token_renewal_in_containers(e2e_admin):
    """Revoke every token: the next calls on both copies work, with one new fetch in all.

    Copy 2 gets the refusal first and renews. Copy 1 still holds the revoked
    token in memory; on its own refusal it must find copy 2's new token in the
    database instead of fetching another one.
    """
    key = e2e_admin.post(
        "/api/apps",
        json={
            "name": f"renew-{int(time.time())}",
            "rules": [{"server": "tickets", "tools": "all-approved"}],
        },
    ).json()["key"]

    async def works(base):
        async with Client(f"{base}/mcp", auth=key) as c:
            return (await c.call_tool("tickets_get_ticket", {"number": 2})).data["number"] == 2

    await eventually(lambda: works(BASE_2), timeout=15)
    await eventually(lambda: works(BASE), timeout=15)
    before = httpx2.get(f"{TOKENS}/stats").json()["fetches"]
    httpx2.post(f"{TOKENS}/control", json={"revoke_all": True})
    assert await works(BASE_2)
    assert await works(BASE)
    assert httpx2.get(f"{TOKENS}/stats").json()["fetches"] == before + 1


def test_image_runs_read_only_as_non_root():
    out = exec_in_stack("sh", "-c", "id -u; touch /app/x 2>&1 || echo read-only")
    lines = out.split()
    assert lines[0] != "0"
    assert "read-only" in out or "Read-only" in out


def test_admin_link_command_works():
    assert "/setup#token=" in exec_in_stack("mcpgw", "admin-link")


@compose_only
@pytest.mark.parametrize(
    ("service", "variable"),
    [("gateway", "MCPGW_IMAGE"), ("gateway-2", "MCPGW_IMAGE"), ("tickets", "MCPGW_SAMPLES_IMAGE")],
)
def test_the_stack_runs_the_images_just_built(service, variable):
    """A stack started from older images passes every other test here, and proves nothing."""
    image = os.environ.get(variable)
    if not image:
        pytest.skip(f"{variable} is set by `make e2e`")
    engine = os.environ.get("MCPGW_COMPOSE", "podman compose").split()[0]

    def inspect(*args: str) -> str:
        return subprocess.run(
            [engine, *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    container = compose("ps", "-q", service).strip()
    assert container, f"{service} isn't running"
    running = inspect("inspect", "--format", "{{.Image}}", container)
    built = inspect("image", "inspect", "--format", "{{.Id}}", image)
    assert running.removeprefix("sha256:") == built.removeprefix("sha256:"), (
        f"{service} runs {running[:19]}, not {image} ({built[:19]})"
    )


@compose_only  # the kind setup (deploy/overlays/dev) sets no metrics token
def test_prometheus_can_scrape_both_copies_with_the_generated_token():
    """The compose setup makes a metrics token at the first start (ADR section 16)."""
    token = compose("exec", "-T", "gateway", "cat", "/var/lib/mcpgw/metrics/token").strip()
    assert len(token) >= 32
    for base in (BASE, BASE_2):
        assert httpx2.get(f"{base}/metrics").status_code == 401
        r = httpx2.get(f"{base}/metrics", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200 and "mcpgw_snapshot_age_seconds" in r.text
