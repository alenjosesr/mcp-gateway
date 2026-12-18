"""Configuration in Git, end to end: admin keys, ``mcpgw apply``, ``propose`` and ``export``.

Real processes throughout: two gateway copies on an empty database, the
sample servers, and ``mcpgw`` itself as a command, as a pipeline runs it. The
first test is release 2's "done when" check: from an empty database, a folder
of files plus one approval gives an app a working ``/mcp`` call. The tests in
this module build on each other in file order, like the pipeline would.
"""

from __future__ import annotations

import copy
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import httpx2
import pytest
import yaml
from fastmcp import Client

from tests.conftest import LOGS
from tests.helpers import (
    ROOT,
    SAMPLE_CLIENT_SECRET,
    SAMPLE_DOCS_KEY,
    Proc,
    Stack,
    eventually,
    free_port,
    wait_http,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")
SOURCE = "support-platform"
TOKEN_VAR = "MCPGW_SECRET_SUPPORT_PLATFORM__TOKEN_SECRET"


@pytest.fixture(scope="module")
def secrets_dir(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("secrets")
    (folder / SOURCE).mkdir()
    (folder / SOURCE / "docs-key").write_text(SAMPLE_DOCS_KEY + "\n")
    (folder / "team-b").mkdir()
    (folder / "team-b" / "key").write_text("team-b-secret\n")
    return folder


@pytest.fixture(scope="module")
def gstack(pg, samples, secrets_dir):
    """Two copies on an empty database; control can read support-platform's secrets."""
    s = Stack(
        pg,
        LOGS / "test_gitops",
        extra_env={
            "MCPGW_SECRETS_DIR": str(secrets_dir),
            TOKEN_VAR: SAMPLE_CLIENT_SECRET,
            "MCPGW_SECRET_TEAM_B__KEY": "team-b-secret",
            "MCPGW_SECRET_REFRESH": "1s",
            # Public hosts go through a (closed) proxy, so a name our DNS can't
            # resolve passes the public-address check, as behind a company proxy.
            # No test calls a public host; internal ones never use the proxy.
            "MCPGW_PROXY": f"http://127.0.0.1:{free_port()}",
        },
    ).start()
    yield s
    s.stop()


def admin_key(stack, source=SOURCE, permissions=("apply",), **extra) -> str:
    body = {"name": f"ci-{source}", "source": source, "permissions": list(permissions), **extra}
    r = stack.api("POST", "/api/admin-keys", json=body)
    assert r.status_code == 201, r.text
    assert r.headers["cache-control"] == "no-store"
    return r.json()["key"]


@pytest.fixture(scope="module")
def key(gstack) -> str:
    return admin_key(gstack)


def allow_host(stack, host: str, sources: list[str], **extra) -> None:
    """An admin allows a host for some sources in Settings."""
    body = {"host": host, "kind": "internal", "allow_http": True, "sources": sources, **extra}
    r = stack.api("POST", "/api/settings/hosts", json=body)
    assert r.status_code == 201, r.text


def hosts(stack) -> dict[str, dict]:
    return {h["host"]: h for h in stack.api("GET", "/api/settings").json()["hosts"]}


def mcpgw(stack, key: str, *args: str) -> subprocess.CompletedProcess:
    """Run ``mcpgw`` as a pipeline would: the address and key in the environment."""
    env = {**os.environ, "MCPGW_URL": stack.url(), "MCPGW_ADMIN_KEY": key}
    return subprocess.run(
        [sys.executable, "-m", "mcpgw.cli", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        cwd=ROOT,
    )


def files_for(samples, *, docs_title="Docs", rules=None, extra_servers=()) -> dict[str, dict]:
    """support-platform's folder: two sign-ins, two servers, one app."""
    return {
        "sign-ins.yaml": {
            "source": SOURCE,
            "sign_ins": [
                {
                    "name": "tickets-token",
                    "type": "service_token",
                    "settings": {
                        "token_url": f"{samples.tokens}/oauth/token",
                        "client_id": "support-platform",
                        "send_credentials": "headers",
                        "credential_names": {"id": "X-Client-Id", "secret": "X-Client-Secret"},
                        "response": {"token": "serviceAccessToken", "expires_in": "expires_in"},
                    },
                    "secrets": {"client_secret": f"${{env:{TOKEN_VAR}}}"},
                },
                {
                    "name": "docs-key",
                    "type": "fixed",
                    "settings": {"header": "X-Api-Key", "prefix": ""},
                    "secrets": {"value": f"${{file:{SOURCE}/docs-key}}"},
                },
            ],
        },
        "servers.yaml": {
            "source": SOURCE,
            "servers": [
                {
                    "name": "tickets",
                    "title": "Tickets",
                    "url": f"http://127.0.0.1:{samples.tickets_port}/mcp",
                    "sign_in": "tickets-token",
                    "allow_http": True,
                },
                {
                    "name": "docs",
                    "title": docs_title,
                    "url": f"http://127.0.0.1:{samples.docs_port}/mcp",
                    "sign_in": "docs-key",
                    "allow_http": True,
                },
                *extra_servers,
            ],
        },
        "apps.yaml": {
            "source": SOURCE,
            "apps": [
                {
                    "name": "support-assistant",
                    "owner": "support-platform",
                    "rules": rules
                    or [
                        {"server": "tickets", "tools": ["get_ticket", "search_tickets"]},
                        {"server": "docs", "tools": "all-approved"},
                        # Never matches an app key; here so a second apply proves groups compare.
                        {
                            "server": "tickets",
                            "tools": ["delete_ticket"],
                            "groups": ["/support-leads"],
                        },
                    ],
                }
            ],
        },
    }


def write_folder(folder: Path, content: dict[str, dict]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.yaml"):
        old.unlink()
    for name, data in content.items():
        (folder / name).write_text(yaml.safe_dump(data, sort_keys=False))
    return folder


def db(stack, pg, statement: str) -> str:
    return pg.sql(statement, db=stack.db_url.rsplit("/", 1)[-1])


async def test_done_when_files_and_one_approval_give_an_app_a_working_call(
    gstack, key, samples, tmp_path_factory
):
    folder = write_folder(tmp_path_factory.mktemp("gitops"), files_for(samples))
    # Internal hosts are the admin's boundary: files can't open one themselves.
    run = mcpgw(gstack, key, "apply", "-f", str(folder))
    assert run.returncode == 1
    assert (
        "servers.yaml:5: An admin must allow the address 127.0.0.1 for source support-platform "
        "in Settings" in run.stderr
    )
    assert "Nothing was changed" in run.stderr
    assert hosts(gstack) == {} and gstack.api("GET", "/api/servers").json() == []

    allow_host(gstack, "127.0.0.1", [SOURCE])
    run = mcpgw(gstack, key, "apply", "-f", str(folder))
    assert run.returncode == 0, run.stderr
    for line in ("+ sign-in  tickets-token", "+ server   tickets", "+ app      support-assistant"):
        assert line in run.stdout
    assert "Applied: 5 to create" in run.stdout  # 2 sign-ins, 2 servers, 1 app

    servers = {s["name"]: s for s in gstack.api("GET", "/api/servers").json()}
    assert servers["tickets"]["source"] == SOURCE and servers["tickets"]["state"] == "on"

    # The health checks read the tools; nothing reaches an app before approval.
    async def both_listed():
        return await _pending(gstack, "tickets") and await _pending(gstack, "docs")

    await eventually(both_listed, timeout=30)
    gstack.approve_all()

    # Keys are secrets, so they never live in Git: the admin makes one in the UI.
    r = gstack.api("POST", "/api/apps/support-assistant/keys", json={"name": "first"})
    assert r.status_code == 201, r.text
    app_key = r.json()["key"]
    gstack.wait_for_key(app_key)
    for port in gstack.ports:  # both copies serve it

        async def works(port=port):
            async with Client(f"http://localhost:{port}/mcp", auth=app_key) as c:
                names = {t.name for t in await c.list_tools()}
                if "tickets_get_ticket" not in names or "docs_get_page" not in names:
                    return False
                ticket = await c.call_tool("tickets_get_ticket", {"number": 1})
                page = await c.call_tool("docs_get_page", {"name": "start"})
                return ticket.data["title"] == "Printer on fire" and page.content

        assert await eventually(works, timeout=20)
        async with Client(f"http://localhost:{port}/mcp", auth=app_key) as c:
            assert "tickets_delete_ticket" not in {t.name for t in await c.list_tools()}


async def _pending(stack, server: str) -> bool:
    return any(a["server"] == server for a in stack.api("GET", "/api/approvals").json())


async def test_a_second_apply_changes_nothing_and_keeps_the_token(
    gstack, key, samples, tmp_path_factory, pg
):
    folder = write_folder(tmp_path_factory.mktemp("gitops"), files_for(samples))
    before = db(gstack, pg, "SELECT name, updated_at FROM sign_in ORDER BY name")
    changes = db(gstack, pg, "SELECT count(*) FROM change_log")
    run = mcpgw(gstack, key, "apply", "-f", str(folder))
    assert run.returncode == 0, run.stderr
    assert "No changes: everything matches the files (5 entries)." in run.stdout
    # Saving a sign-in would throw its token away; an unchanged one isn't saved.
    assert db(gstack, pg, "SELECT name, updated_at FROM sign_in ORDER BY name") == before
    assert db(gstack, pg, "SELECT count(*) FROM change_log") == changes


async def test_a_changed_file_shows_its_diff_and_dry_run_changes_nothing(
    gstack, key, samples, tmp_path_factory
):
    changed = files_for(
        samples,
        docs_title="Company docs",
        rules=[
            {"server": "tickets", "tools": ["get_ticket"]},
            {"server": "docs", "tools": "all-approved"},
        ],
    )
    folder = write_folder(tmp_path_factory.mktemp("gitops"), changed)
    dry = mcpgw(gstack, key, "apply", "-f", str(folder), "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "dry run, nothing was changed" in dry.stdout
    assert "~ server   docs  change" in dry.stdout
    assert "title: Docs -> Company docs" in dry.stdout
    assert "rule - tickets: get_ticket, search_tickets" in dry.stdout
    assert "rule + tickets: get_ticket" in dry.stdout
    assert "Plan: 0 to create, 2 to change" in dry.stdout
    assert gstack.api("GET", "/api/servers/docs").json()["title"] == "Docs"

    run = mcpgw(gstack, key, "apply", "-f", str(folder))
    assert run.returncode == 0, run.stderr
    assert "Applied: 0 to create, 2 to change" in run.stdout
    assert gstack.api("GET", "/api/servers/docs").json()["title"] == "Company docs"
    rules = gstack.api("GET", "/api/apps/support-assistant").json()["rules"]
    assert {"server": "tickets", "tools": ["get_ticket"]} in rules
    changes = gstack.api("GET", "/api/activity/changes").json()
    assert any(
        c["action"] == "apply-update" and c["name"] == "docs" and SOURCE in c["actor"]
        for c in changes
    )


async def test_a_plan_key_shows_the_plan_and_can_change_nothing(
    gstack, samples, tmp_path_factory, pg
):
    # The key a pull request's pipeline holds: the plan, nothing else.
    plan = admin_key(gstack, permissions=("plan",))
    folder = write_folder(
        tmp_path_factory.mktemp("gitops"), files_for(samples, docs_title="Planned title")
    )
    changes = db(gstack, pg, "SELECT count(*) FROM change_log")
    dry = mcpgw(gstack, plan, "apply", "-f", str(folder), "--prune", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "title: Company docs -> Planned title" in dry.stdout
    for extra in ((), ("--prune",)):
        run = mcpgw(gstack, plan, "apply", "-f", str(folder), *extra)
        assert run.returncode == 1
        assert "may only show the plan (--dry-run)" in run.stderr
    r = httpx2.post(
        gstack.url() + "/api/apply",
        json={"source": SOURCE},
        headers={"Authorization": f"Bearer {plan}"},
    )
    assert r.status_code == 403
    assert gstack.api("GET", "/api/servers/docs").json()["title"] == "Company docs"
    assert db(gstack, pg, "SELECT count(*) FROM change_log") == changes
    # Nor may it propose.
    r = httpx2.post(
        gstack.url() + "/api/propose",
        json={"server": "docs", "url": "https://staging.invalid/mcp", "tools": []},
        headers={"Authorization": f"Bearer {plan}"},
    )
    assert r.status_code == 403 and "may not propose" in r.json()["detail"]


def _as_applied(samples, **servers) -> dict[str, dict]:
    """The files as the tests above left them, with extra fields on named servers."""
    content = files_for(
        samples,
        docs_title="Company docs",
        rules=[
            {"server": "tickets", "tools": ["get_ticket"]},
            {"server": "docs", "tools": "all-approved"},
        ],
    )
    for server in content["servers.yaml"]["servers"]:
        server.update(servers.get(server["name"], {}))
    return content


async def test_files_cannot_approve_their_own_tools_with_on_change_accept(
    gstack, key, samples, tmp_path_factory, pg
):
    # The attack: a team's file sets on_change: accept, then a new tool arrives.
    accept = {"on_change": "accept"}
    content = _as_applied(samples, tickets=accept)
    new = {"name": "tickets-2", "url": f"http://127.0.0.1:{samples.docs_port}/v2", **accept}
    content["servers.yaml"]["servers"].append({**new, "allow_http": True})
    folder = write_folder(tmp_path_factory.mktemp("gitops"), content)
    run = mcpgw(gstack, key, "apply", "-f", str(folder))
    assert run.returncode == 1, run.stdout
    refused = "on_change: accept needs an admin; servers from files are always reviewed"
    assert run.stderr.count(refused) == 2, run.stderr  # a changed server and a new one
    assert f"servers.yaml:8: {refused}" in run.stderr
    assert "Nothing was changed" in run.stderr
    on_change = "SELECT name, on_change FROM server WHERE source = 'support-platform' ORDER BY 1"
    assert db(gstack, pg, on_change).split() == ["docs|review", "tickets|review"]

    proposer = admin_key(gstack, permissions=["propose"])
    tool = {"name": "delete_everything", "description": "Deletes it all.", "inputSchema": {}}
    r = httpx2.post(
        gstack.url() + "/api/propose",
        json={"server": "tickets", "url": "https://staging.invalid/mcp", "tools": [tool]},
        headers={"Authorization": f"Bearer {proposer}"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["tools"] == [
        {"tool": "delete_everything", "state": "pending", "new": True, "refuses_old_inputs": []}
    ]
    waiting = [a for a in gstack.api("GET", "/api/approvals").json() if a["server"] == "tickets"]
    assert [a["tool"] for a in waiting] == ["delete_everything"]
    r = gstack.api("POST", f"/api/approvals/{waiting[0]['id']}/reject", json={})
    assert r.status_code == 200, r.text

    # An admin may choose accept in the UI. Files that leave on_change out keep it,
    # files that say accept then match it, and files may always ask for review.
    r = gstack.api("PATCH", "/api/servers/tickets", json={"on_change": "accept"})
    assert r.status_code == 200, r.text
    for content in (_as_applied(samples), _as_applied(samples, tickets=accept)):
        run = mcpgw(gstack, key, "apply", "-f", str(write_folder(folder, content)))
        assert run.returncode == 0 and "No changes" in run.stdout, run.stdout + run.stderr
    assert "tickets|accept" in db(gstack, pg, on_change).split()
    review = _as_applied(samples, tickets={"on_change": "review"})
    run = mcpgw(gstack, key, "apply", "-f", str(write_folder(folder, review)))
    assert run.returncode == 0 and "on_change: accept -> review" in run.stdout, run.stdout
    assert "tickets|review" in db(gstack, pg, on_change).split()


async def test_an_admins_accept_ends_when_the_server_moves(
    gstack, key, samples, tmp_path_factory, pg, secrets_dir
):
    # Accept was chosen for one address and sign-in. A team that points the server
    # somewhere else must not keep it, or the new address's tools are approved unseen.
    folder = tmp_path_factory.mktemp("gitops")
    on_change = "SELECT name, on_change FROM server WHERE name IN ('tickets', 'docs') ORDER BY 1"
    last_why = (
        "SELECT after->>'why' FROM change_log WHERE kind = 'server' AND name = '{}' "
        "ORDER BY id DESC LIMIT 1"
    )
    proposer = admin_key(gstack, permissions=["propose"])
    tickets = f"http://127.0.0.1:{samples.tickets_port}/mcp"
    redefined = _as_applied(samples)  # same sign-in name, other settings
    redefined["sign-ins.yaml"]["sign_ins"][0]["settings"]["client_id"] = "support-platform-v2"
    cases = (
        ("address", _as_applied(samples, tickets={"url": tickets + "?v=2"})),
        ("sign-in", _as_applied(samples, tickets={"sign_in": "docs-key"})),
        ("sign-in tickets-token", redefined),
    )
    for i, (moved, content) in enumerate(cases):
        r = gstack.api("PATCH", "/api/servers/tickets", json={"on_change": "accept"})
        assert r.status_code == 200, r.text
        if moved != "sign-in tickets-token":  # files can't keep accept while moving it
            keep = copy.deepcopy(content)
            keep["servers.yaml"]["servers"][0]["on_change"] = "accept"
            run = mcpgw(gstack, key, "apply", "-f", str(write_folder(folder, keep)))
            assert run.returncode == 1 and "on_change: accept needs an admin" in run.stderr
        run = mcpgw(gstack, key, "apply", "-f", str(write_folder(folder, content)))
        why = f"auto-accept switched off: {moved} changed by {SOURCE}"
        assert run.returncode == 0, run.stdout + run.stderr
        assert "on_change: accept -> review" in run.stdout and f"why: {why}" in run.stdout
        assert db(gstack, pg, on_change).split() == ["docs|review", "tickets|review"], moved
        assert db(gstack, pg, last_why.format("tickets")) == why
        # A new tool from the new address waits for review.
        tool = {"name": f"drop_{i}", "inputSchema": {}}
        r = httpx2.post(
            gstack.url() + "/api/propose",
            json={"server": "tickets", "url": tickets, "tools": [tool]},
            headers={"Authorization": f"Bearer {proposer}"},
        )
        assert r.status_code == 200 and r.json()["tools"][0]["state"] == "pending", r.text
        item = next(
            a for a in gstack.api("GET", "/api/approvals").json() if a["tool"] == tool["name"]
        )
        assert gstack.api("POST", f"/api/approvals/{item['id']}/reject").status_code == 200
        run = mcpgw(gstack, key, "apply", "-f", str(write_folder(folder, _as_applied(samples))))
        assert run.returncode == 0, run.stdout + run.stderr

    # A new secret value behind the same reference is a rotation, not a move.
    assert gstack.api("PATCH", "/api/servers/docs", json={"on_change": "accept"}).status_code == 200
    refreshes = "SELECT count(*) FROM change_log WHERE action = 'refresh-secret'"
    before = int(db(gstack, pg, refreshes))
    path = secrets_dir / SOURCE / "docs-key"
    path.write_text("a-rotated-key\n")
    try:

        async def rotated(n=1):
            return int(db(gstack, pg, refreshes)) >= before + n

        await eventually(rotated, timeout=15)
        assert db(gstack, pg, on_change).split() == ["docs|accept", "tickets|review"]
    finally:
        path.write_text(SAMPLE_DOCS_KEY + "\n")
    await eventually(lambda: rotated(2), timeout=15)
    assert db(gstack, pg, on_change).split() == ["docs|accept", "tickets|review"]
    assert gstack.api("PATCH", "/api/servers/docs", json={"on_change": "review"}).status_code == 200

    # The same in the UI: a new address ends accept, unless the admin chooses it again.
    body = {"name": "ui-accept", "url": tickets, "allow_http": True, "on_change": "accept"}
    assert gstack.api("POST", "/api/servers", json=body).status_code == 201
    r = gstack.api("PATCH", "/api/servers/ui-accept", json={"url": tickets + "?v=2"})
    assert r.status_code == 200, r.text
    assert gstack.api("GET", "/api/servers/ui-accept").json()["on_change"] == "review"
    assert (
        db(gstack, pg, last_why.format("ui-accept"))
        == "auto-accept switched off: address changed by admin"
    )
    again = {"url": tickets + "?v=3", "on_change": "accept"}
    assert gstack.api("PATCH", "/api/servers/ui-accept", json=again).status_code == 200
    assert gstack.api("GET", "/api/servers/ui-accept").json()["on_change"] == "accept"
    # A sign-in edited in the UI is another sign-in too, for every accept server using it.
    key_body = {"name": "ui-key", "type": "fixed", "settings": {"header": "X-Api-Key"}}
    r = gstack.api("POST", "/api/sign-ins", json={**key_body, "secrets": {"value": "k1"}})
    assert r.status_code == 201, r.text
    use = {"sign_in": "ui-key", "secrets": {"value": "k1"}, "on_change": "accept"}
    r = gstack.api("PATCH", "/api/servers/ui-accept", json=use)
    assert r.status_code == 200, r.text
    assert gstack.api("GET", "/api/servers/ui-accept").json()["on_change"] == "accept"
    r = gstack.api("PATCH", "/api/sign-ins/ui-key", json={"secrets": {"value": "k2"}})
    assert r.status_code == 200, r.text  # a new secret is a rotation
    assert gstack.api("GET", "/api/servers/ui-accept").json()["on_change"] == "accept"
    r = gstack.api("PATCH", "/api/sign-ins/ui-key", json={"settings": {"header": "X-Other"}})
    assert r.status_code == 200, r.text
    assert gstack.api("GET", "/api/servers/ui-accept").json()["on_change"] == "review"
    assert (
        db(gstack, pg, last_why.format("ui-accept"))
        == "auto-accept switched off: sign-in ui-key changed by admin"
    )
    assert gstack.api("DELETE", "/api/servers/ui-accept").status_code == 200
    assert gstack.api("DELETE", "/api/sign-ins/ui-key").status_code == 200


async def test_an_admin_can_switch_a_file_entry_off_but_not_edit_it_and_apply_keeps_it_off(
    gstack, key, samples, tmp_path_factory
):
    for path, what in (("/api/servers/docs", "server"), ("/api/apps/support-assistant", "app")):
        r = gstack.api("PATCH", path, json={"title": "renamed in the UI"})
        assert r.status_code == 409 and "change it there" in r.json()["detail"], what
        assert gstack.api("DELETE", path).status_code == 409
        assert gstack.api("PATCH", path, json={"state": "off"}).status_code == 200
    assert gstack.api("PUT", "/api/apps/support-assistant/rules", json=[]).status_code == 409

    # The files change something else on both; apply updates it and leaves both off.
    content = files_for(samples, docs_title="Docs again")
    content["apps.yaml"]["apps"][0]["calls_per_minute"] = 300
    folder = write_folder(tmp_path_factory.mktemp("gitops"), content)
    run = mcpgw(gstack, key, "apply", "-f", str(folder), "--prune")
    assert run.returncode == 0, run.stderr
    assert "! server   docs  switched off by an admin; apply leaves it off" in run.stdout
    assert "! app      support-assistant  switched off by an admin" in run.stdout
    assert gstack.api("GET", "/api/servers/docs").json()["state"] == "off"
    app = gstack.api("GET", "/api/apps/support-assistant").json()
    assert app["state"] == "off" and app["calls_per_minute"] == 300

    # The admin's own off can be undone by the admin.
    for path in ("/api/servers/docs", "/api/apps/support-assistant"):
        assert gstack.api("PATCH", path, json={"state": "on"}).status_code == 200


async def test_prune_switches_missing_entries_off_and_a_returning_one_on(
    gstack, key, samples, tmp_path_factory
):
    extra = {"name": "legacy", "url": "https://legacy.invalid/mcp", "host_kind": "public"}
    with_legacy = files_for(samples, extra_servers=[extra])
    folder = write_folder(tmp_path_factory.mktemp("gitops"), with_legacy)
    run = mcpgw(gstack, key, "apply", "-f", str(folder))
    assert run.returncode == 0, run.stderr
    assert "+ host     legacy.invalid" in run.stdout  # public, HTTPS: files may add it
    assert gstack.api("GET", "/api/servers/legacy").json()["state"] == "on"
    assert hosts(gstack)["legacy.invalid"] == {
        "host": "legacy.invalid",
        "kind": "public",
        "allow_http": False,
        "sources": [SOURCE],
        "channels": [],
    }

    without = write_folder(
        tmp_path_factory.mktemp("gitops"), files_for(samples, docs_title="Docs again")
    )
    run = mcpgw(gstack, key, "apply", "-f", str(without))
    assert "Not in these files: server legacy. Apply with --prune" in run.stdout
    assert gstack.api("GET", "/api/servers/legacy").json()["state"] == "on"
    run = mcpgw(gstack, key, "apply", "-f", str(without), "--prune")
    assert run.returncode == 0, run.stderr
    assert "- server   legacy  switch off: not in the files" in run.stdout
    assert gstack.api("GET", "/api/servers/legacy").json()["state"] == "pruned"
    # The source comes off the host; the host itself stays, and so does the admin's.
    assert hosts(gstack)["legacy.invalid"]["sources"] == []
    assert hosts(gstack)["127.0.0.1"]["sources"] == [SOURCE]
    # Pruned is not the admin's off: the admin can't switch it on, but may delete it.
    r = gstack.api("PATCH", "/api/servers/legacy", json={"state": "on"})
    assert r.status_code == 409 and "Add it back" in r.json()["detail"]

    run = mcpgw(gstack, key, "apply", "-f", str(folder), "--prune")
    assert run.returncode == 0, run.stderr
    assert "state: pruned -> on" in run.stdout
    assert gstack.api("GET", "/api/servers/legacy").json()["state"] == "on"
    assert hosts(gstack)["legacy.invalid"]["sources"] == [SOURCE]

    assert mcpgw(gstack, key, "apply", "-f", str(without), "--prune").returncode == 0
    assert gstack.api("DELETE", "/api/servers/legacy").status_code == 200


async def test_an_admins_off_sticks_across_prune_and_return(gstack, key, samples, tmp_path_factory):
    extra = {"name": "held", "url": "https://held.invalid/mcp", "host_kind": "public"}
    folder = write_folder(
        tmp_path_factory.mktemp("gitops"),
        files_for(samples, docs_title="Docs again", extra_servers=[extra]),
    )
    without = write_folder(
        tmp_path_factory.mktemp("gitops"), files_for(samples, docs_title="Docs again")
    )
    assert mcpgw(gstack, key, "apply", "-f", str(folder)).returncode == 0
    assert gstack.api("PATCH", "/api/servers/held", json={"state": "off"}).status_code == 200
    # Prune leaves the admin's off alone, and the entry's return doesn't switch it on.
    run = mcpgw(gstack, key, "apply", "-f", str(without), "--prune")
    assert "server   held" not in run.stdout  # only its host loses the source
    assert gstack.api("GET", "/api/servers/held").json()["state"] == "off"
    run = mcpgw(gstack, key, "apply", "-f", str(folder), "--prune")
    assert "switched off by an admin" in run.stdout
    assert gstack.api("GET", "/api/servers/held").json()["state"] == "off"


async def test_files_add_only_public_https_hosts_and_never_change_an_admins_host(
    gstack, pg, tmp_path_factory
):
    team_h = admin_key(gstack, "team-h")
    path = tmp_path_factory.mktemp("team-h") / "team-h.yaml"
    path.write_text(
        textwrap.dedent(
            """\
            source: team-h
            servers:
              - name: wiki-h
                url: https://wiki.corp.invalid/mcp
              - name: plain-h
                url: http://plain.invalid/mcp
                host_kind: public
                allow_http: true
              - name: disguised-h
                url: http://2130706433/mcp
                allow_http: true
              - name: loopback-h
                url: https://localhost/mcp
                host_kind: public
              - name: fine-h
                url: https://fine-h.invalid/mcp
                host_kind: public
            """
        )
    )
    before = db(gstack, pg, "SELECT host, kind, allow_http, sources FROM allowed_host")
    run = mcpgw(gstack, team_h, "apply", "-f", str(path))
    assert run.returncode == 1
    for line in (
        "team-h.yaml:4: An admin must allow internal host wiki.corp.invalid for source team-h",
        "team-h.yaml:6: An admin must allow plain HTTP to host plain.invalid for source team-h",
        "team-h.yaml:10: An admin must allow the address 2130706433 for source team-h",
        "team-h.yaml:13: An admin must allow host localhost for source team-h in Settings: "
        "localhost is marked public but resolves to the private address",
    ):
        assert line in run.stderr
    # One problem anywhere changes nothing, not even the host that was fine.
    assert db(gstack, pg, "SELECT host, kind, allow_http, sources FROM allowed_host") == before
    assert "fine-h.invalid" not in hosts(gstack)

    # The admin allows the internal host for team-h. Its kind and plain-HTTP
    # choice stay the admin's, whatever the files say.
    allow_host(gstack, "wiki.corp.invalid", ["team-h", "ui"], allow_http=False)
    path.write_text(
        "source: team-h\nservers:\n  - name: wiki-h\n"
        "    url: http://wiki.corp.invalid/mcp\n    allow_http: true\n"
    )
    run = mcpgw(gstack, team_h, "apply", "-f", str(path))
    assert "team-h.yaml:4: An admin must accept plain HTTP for host wiki.corp.invalid" in run.stderr
    path.write_text(
        "source: team-h\nservers:\n  - name: wiki-h\n"
        "    url: https://wiki.corp.invalid/mcp\n    host_kind: public\n"
    )
    run = mcpgw(gstack, team_h, "apply", "-f", str(path))
    assert run.returncode == 0, run.stderr
    assert "host" not in run.stdout
    wiki = {"kind": "internal", "allow_http": False, "sources": ["team-h", "ui"], "channels": []}
    assert hosts(gstack)["wiki.corp.invalid"] == {"host": "wiki.corp.invalid", **wiki}

    # Prune takes team-h off the admin's host, and leaves the host and "ui" on it.
    path.write_text("source: team-h\n")
    run = mcpgw(gstack, team_h, "apply", "-f", str(path), "--prune")
    assert run.returncode == 0, run.stderr
    assert hosts(gstack)["wiki.corp.invalid"]["sources"] == ["ui"]
    assert gstack.api("GET", "/api/servers/wiki-h").json()["state"] == "pruned"


async def test_a_key_cannot_touch_another_sources_entries_servers_or_hosts(
    gstack, samples, tmp_path_factory
):
    team_b = admin_key(gstack, "team-b")
    folder = tmp_path_factory.mktemp("team-b")

    def apply(text: str) -> subprocess.CompletedProcess:
        (folder / "team-b.yaml").write_text(textwrap.dedent(text))
        return mcpgw(gstack, team_b, "apply", "-f", str(folder / "team-b.yaml"))

    # Another source's server, by name. The message points at the file and line.
    run = apply(
        """\
        source: team-b
        servers:
          - name: docs
            url: http://docs-b.invalid/mcp
        """
    )
    assert run.returncode == 1
    assert "team-b.yaml:3: the server docs belongs to support-platform" in run.stderr
    assert "Nothing was changed" in run.stderr

    # Another source's host, and another source's files.
    run = apply(
        f"""\
        source: team-b
        servers:
          - name: tickets-b
            url: http://127.0.0.1:{samples.tickets_port}/other
        """
    )
    assert (
        "team-b.yaml:4: An admin must allow the address 127.0.0.1 for source team-b" in run.stderr
    )
    run = apply("source: support-platform\n")
    assert (
        run.returncode == 1 and "belongs to team-b; it can't apply files of support" in run.stderr
    )

    # Even on a shared host, an address another source registered stays theirs,
    # in any spelling. A name or password in an address is refused outright.
    allow_host(gstack, "127.0.0.1", [SOURCE, "team-b"])
    port = samples.tickets_port
    for spelling in (f"{port}/mcp", f"{port}//mcp/", f"{port}/mcp#top", f"{port}/mcp/"):
        run = apply(
            f"""\
            source: team-b
            servers:
              - name: tickets-b
                url: http://127.0.0.1:{spelling}
                allow_http: true
            """
        )
        assert run.returncode == 1, spelling
        assert (
            "already registered as the server tickets, which belongs to support-platform"
            in run.stderr
        ), spelling
    run = apply(
        f"""\
        source: team-b
        servers:
          - name: tickets-b
            url: http://someone@127.0.0.1:{port}/other
        """
    )
    assert "team-b.yaml:4: " in run.stderr and "user name or password" in run.stderr

    # Rules may name only the source's servers, unless an admin added one to the key.
    rule_on_docs = """\
        source: team-b
        apps:
          - name: helper-b
            rules:
              - server: docs
                tools: all-approved
        """
    run = apply(rule_on_docs)
    assert "team-b.yaml:5: rules may name only servers of team-b" in run.stderr
    shared = admin_key(gstack, "team-b", servers=["docs"])
    (folder / "team-b.yaml").write_text(textwrap.dedent(rule_on_docs))
    run = mcpgw(gstack, shared, "apply", "-f", str(folder / "team-b.yaml"))
    assert run.returncode == 0, run.stderr

    # Another team's secrets, by variable or by file, and UI entries.
    run = apply(
        """\
        source: team-b
        sign_ins:
          - name: borrowed
            type: fixed
            secrets:
              value: ${env:MCPGW_SECRET_SUPPORT_PLATFORM__TOKEN_SECRET}
          - name: borrowed-file
            type: fixed
            secrets:
              value: ${file:team-b/../support-platform/docs-key}
        """
    )
    assert (
        "team-b.yaml:6: the variable 'MCPGW_SECRET_SUPPORT_PLATFORM__TOKEN_SECRET' must start"
        in run.stderr
    )
    assert (
        "team-b.yaml:10: 'team-b/../support-platform/docs-key' must not contain '..'" in run.stderr
    )
    gstack.api("POST", "/api/apps", json={"name": "made-in-ui"})
    run = apply("source: team-b\napps:\n  - name: made-in-ui\n")
    assert "the app made-in-ui was added in the UI" in run.stderr
    assert gstack.api("GET", "/api/apps/helper-b").json()["source"] == "team-b"


async def test_expired_and_unknown_admin_keys_are_refused(gstack, pg):
    old = admin_key(gstack, "team-c", days=1)
    db(
        gstack,
        pg,
        "UPDATE api_key SET expires_at = now() - interval '1 day' WHERE source = 'team-c'",
    )
    run = mcpgw(gstack, old, "export")
    assert run.returncode == 1 and "expired on" in run.stderr
    run = mcpgw(gstack, "mgwa_not-a-real-key", "export")
    assert run.returncode == 1 and "needs an admin key" in run.stderr


async def test_each_kind_of_key_is_refused_on_the_others_api(gstack, key):
    app_key = gstack.add_app("plain-app", [])
    url = gstack.url()
    # Real company tokens are refused here in test_company_tokens.py, which has Keycloak.
    for token in (app_key, f"mgwa_{app_key[4:]}"):
        for method, path in (
            ("POST", "/api/apply"),
            ("GET", "/api/export"),
            ("GET", "/api/whoami"),
        ):
            r = httpx2.request(
                method,
                url + path,
                json={"source": SOURCE},
                headers={"Authorization": f"Bearer {token}"},
            )
            # 401, or 403 for a change without the UI's CSRF header: never let in.
            assert r.status_code in (401, 403), (token[:6], path, r.text)
            assert "admin key" in r.json()["detail"] or "CSRF" in r.json()["detail"]
    # The admin key: not on /mcp, and not on the UI's admin API, where it is
    # recognised and refused (403), whatever its permissions.
    for port in gstack.ports:
        r = httpx2.post(
            f"http://localhost:{port}/mcp/",
            headers={
                "Authorization": f"Bearer {key}",
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r.status_code == 401
    pending = gstack.api("GET", "/api/approvals").json()
    for method, path in (
        ("GET", "/api/servers"),
        ("POST", "/api/apps"),
        ("GET", "/api/admin-keys"),
        ("POST", "/api/admin-keys"),
        ("POST", "/api/settings/hosts"),
        ("POST", f"/api/approvals/{pending[0]['id'] if pending else 'x'}/approve"),
        ("PATCH", "/api/servers/docs"),
    ):
        r = httpx2.request(
            method,
            url + path,
            json={"name": "x", "host": "evil.example.com", "state": "off"},
            headers={"Authorization": f"Bearer {key}", "x-mcpgw-csrf": "1"},
        )
        assert r.status_code == 403, (path, r.text)
        assert "only for mcpgw apply, propose and export" in r.json()["detail"]
    assert gstack.api("GET", "/api/servers/docs").json()["state"] == "on"
    # And each permission is its own.
    proposer = admin_key(gstack, permissions=["propose"])
    r = httpx2.post(
        url + "/api/apply", json={"source": SOURCE}, headers={"Authorization": f"Bearer {proposer}"}
    )
    assert r.status_code == 403 and "may not apply" in r.json()["detail"]
    r = httpx2.post(
        url + "/api/propose",
        json={"server": "tickets", "url": "http://x/mcp", "tools": []},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert r.status_code == 403 and "may not propose" in r.json()["detail"]


async def test_admin_keys_are_listed_without_the_key_audited_and_revocable(gstack, pg):
    secret = admin_key(gstack, "team-d", permissions=["apply", "propose"], days=30)
    keys = gstack.api("GET", "/api/admin-keys").json()
    mine = next(k for k in keys if k["source"] == "team-d")
    assert mine["permissions"] == ["apply", "propose"] and secret not in str(keys)
    assert secret.startswith(mine["prefix"])
    stored = db(gstack, pg, "SELECT hash FROM api_key WHERE source = 'team-d'")
    assert stored and secret not in stored and len(stored) == 64
    assert (
        httpx2.get(
            gstack.url() + "/api/whoami", headers={"Authorization": f"Bearer {secret}"}
        ).json()["source"]
        == "team-d"
    )
    assert gstack.api("DELETE", f"/api/admin-keys/{mine['id']}").status_code == 200
    r = httpx2.get(gstack.url() + "/api/whoami", headers={"Authorization": f"Bearer {secret}"})
    assert r.status_code == 401
    actions = {(c["action"], c["kind"]) for c in gstack.api("GET", "/api/activity/changes").json()}
    assert {("create", "admin_key"), ("revoke", "admin_key")} <= actions


async def test_a_replaced_secret_file_is_read_again(gstack, pg, secrets_dir):
    """Control reads references again (every second here, every minute by default)."""
    path = secrets_dir / SOURCE / "docs-key"
    before = int(db(gstack, pg, "SELECT count(*) FROM change_log WHERE action = 'refresh-secret'"))
    path.write_text("a-replaced-key\n")
    try:

        async def refreshed():
            n = db(gstack, pg, "SELECT count(*) FROM change_log WHERE action = 'refresh-secret'")
            return int(n) > before

        await eventually(refreshed, timeout=15)
    finally:
        path.write_text(SAMPLE_DOCS_KEY + "\n")

    async def back():
        n = db(gstack, pg, "SELECT count(*) FROM change_log WHERE action = 'refresh-secret'")
        return int(n) >= before + 2

    await eventually(back, timeout=15)
    assert gstack.api("POST", "/api/servers/docs/test").json()["ok"]


@pytest.fixture
def staging(samples, tmp_path):
    """A second ticket server, as a pipeline's test address, with a new description."""
    port = free_port()
    env = {
        "SAMPLE_TOKENS_URL": samples.tokens,
        "SAMPLE_TEST_HOOKS": "1",
        "HOST": "127.0.0.1",
        "PORT": str(port),
    }
    proc = Proc(
        "staging", [sys.executable, "samples/tickets.py"], env, tmp_path / "staging.log"
    ).start()
    try:
        wait_http(f"http://127.0.0.1:{port}/mcp")
        httpx2.post(f"http://127.0.0.1:{port}/control", json={"suffix": " Now with history."})
        token = httpx2.post(
            f"{samples.tokens}/oauth/token",
            headers={"X-Client-Id": "support-platform", "X-Client-Secret": SAMPLE_CLIENT_SECRET},
        ).json()["serviceAccessToken"]
        yield f"http://127.0.0.1:{port}/mcp", token
    finally:
        proc.stop()


async def test_propose_puts_new_definitions_up_for_review_before_the_rollout(gstack, staging):
    url, token = staging
    proposer = admin_key(gstack, permissions=["propose"])
    args = ("propose", "tickets", "--url", url, "--header", f"Authorization: Bearer {token}")
    run = mcpgw(gstack, proposer, *args, "--fail-if-pending")
    assert run.returncode == 4, run.stderr
    assert "get_ticket: waits for review (new)" in run.stdout
    assert "search_tickets: approved" in run.stdout
    item = next(a for a in gstack.api("GET", "/api/approvals").json() if a["tool"] == "get_ticket")
    assert "Now with history." in item["definition"]["description"]
    assert item["previous"] and "Now with history." not in item["previous"]["description"]
    assert url in item["proposed_by"] and item["refuses_old_inputs"] == []
    # Apps still get the approved text: the production server didn't change.
    tools = {t["tool"]: t for t in gstack.api("GET", "/api/tools").json()}
    assert "history" not in tools["get_ticket"]["description"]

    gstack.approve_all("tickets")
    run = mcpgw(gstack, proposer, *args, "--fail-if-pending")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "all approved" in run.stdout
    # A server of another source can't be proposed for.
    other = admin_key(gstack, "team-b", permissions=["propose"])
    run = mcpgw(gstack, other, *args)
    assert run.returncode == 1 and "isn't one of team-b's" in run.stderr


async def test_export_writes_the_approved_state_the_same_way_every_time(gstack, key, pg, tmp_path):
    # A definition that waits for review is not part of the approved state.
    r = httpx2.post(
        gstack.url() + "/api/propose",
        json={
            "server": "tickets",
            "url": "https://staging.invalid/mcp",
            "tools": [{"name": "get_ticket", "description": "Not reviewed.", "inputSchema": {}}],
        },
        headers={"Authorization": f"Bearer {admin_key(gstack, permissions=['propose'])}"},
    )
    assert r.status_code == 200, r.text
    pending = db(
        gstack, pg, "SELECT fingerprint FROM tool_definition WHERE state = 'pending'"
    ).split()
    assert pending
    first, second = tmp_path / "one.yaml", tmp_path / "two.yaml"
    assert mcpgw(gstack, key, "export", "-o", str(first)).returncode == 0
    assert mcpgw(gstack, key, "export", "--source", SOURCE, "-o", str(second)).returncode == 0
    assert first.read_bytes() == second.read_bytes()
    data = yaml.safe_load(first.read_text())
    exported = {
        (server, tool, d["fingerprint"])
        for server, entry in data["servers"].items()
        for tool, defs in entry["tools"].items()
        for d in defs
    }
    rows = db(
        gstack,
        pg,
        "SELECT s.name, d.original_name, d.fingerprint FROM tool_definition d "
        "JOIN server s ON s.id = d.server_id "
        "WHERE s.source = 'support-platform' AND d.state = 'approved'",
    )
    assert exported == {tuple(line.split("|")) for line in rows.splitlines()}
    assert not {fp for _, _, fp in exported} & set(pending)
    assert {"tickets", "docs"} <= set(data["servers"])
    assert "made-in-ui" not in first.read_text()
    run = mcpgw(gstack, key, "export", "--source", "team-b")
    assert run.returncode == 1 and "can export only that source" in run.stderr


async def test_applies_of_two_sources_at_once_wait_for_each_other(gstack):
    # Both add the same public host: without the shared lock, both insert it (a 500),
    # or the second overwrites the first one's source on it.
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    teams = ("team-x", "team-y")
    keys = {t: admin_key(gstack, t) for t in teams}
    rounds = 6
    start = Barrier(len(teams))

    def apply(team: str, n: int) -> httpx2.Response:
        doc = {
            "source": team,
            "servers": [
                {
                    "name": f"{team}-{n}",
                    "url": f"https://shared-{n}.invalid/{team}",
                    "host_kind": "public",
                }
            ],
        }
        start.wait(timeout=30)
        return httpx2.post(
            gstack.url() + "/api/apply",
            json=doc,
            headers={"Authorization": f"Bearer {keys[team]}"},
            timeout=60,
        )

    with ThreadPoolExecutor(len(teams)) as pool:
        for n in range(rounds):
            results = list(pool.map(apply, teams, [n] * len(teams)))
            assert [r.status_code for r in results] == [200, 200], [r.text for r in results]
    allowed = hosts(gstack)
    for n in range(rounds):
        assert sorted(allowed[f"shared-{n}.invalid"]["sources"]) == list(teams)


async def test_propose_cannot_flood_the_approval_queue(gstack, pg):
    proposer = admin_key(gstack, permissions=["propose"])

    def propose(prefix: str, n: int) -> httpx2.Response:
        tools = [{"name": f"{prefix}_{i}", "inputSchema": {}} for i in range(n)]
        return httpx2.post(
            gstack.url() + "/api/propose",
            json={"server": "docs", "url": "https://staging.invalid/mcp", "tools": tools},
            headers={"Authorization": f"Bearer {proposer}"},
            timeout=60,
        )

    pending = (
        "SELECT count(*) FROM tool_definition "
        "WHERE state = 'pending' AND original_name LIKE 'flood%'"
    )
    try:
        assert propose("flood_a", 300).status_code == 200
        r = propose("flood_b", 300)
        assert r.status_code == 409, r.text[:300]
        assert "would have 600 definitions waiting for review; at most 500" in r.json()["detail"]
        assert db(gstack, pg, pending) == "300"  # nothing of the second one was kept
        # Proposing the same names again replaces them; the queue doesn't grow.
        assert propose("flood_a", 300).status_code == 200
        assert db(gstack, pg, pending) == "300"
        # Two at once can't both pass the cap: one waits for the other.
        db(gstack, pg, "DELETE FROM tool_definition WHERE original_name LIKE 'flood%'")
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(2) as pool:
            both = list(pool.map(propose, ["flood_c", "flood_d"], [300, 300]))
        assert sorted(r.status_code for r in both) == [200, 409], [r.text[:200] for r in both]
        assert db(gstack, pg, pending) == "300"
    finally:
        db(gstack, pg, "DELETE FROM tool_definition WHERE original_name LIKE 'flood%'")
