"""Every route of the admin API says who may use it (ADR section 15, "Who can do what").

This walks the real FastAPI app, so a route added later can't forget its
check: every change (POST, PUT, PATCH, DELETE) needs ``current_editor``, every
read needs at least ``current_viewer``. The few exceptions are listed here by
name, each with its reason, so adding one is a visible decision in review.

Admin keys (``mgwa_…``, for pipelines) reach exactly the pipeline endpoints,
which ask for ``current_admin_key`` instead; ``current_viewer`` and
``current_editor`` refuse them, so they never reach a UI route such as
approving tools, settings or keys.
The integration test ``tests/integration/test_console_login.py`` then calls
every changing route as a real viewer and expects 403.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute, iter_route_contexts

from mcpgw.api import deps
from mcpgw.api.deps import (
    Principal,
    current_admin_key,
    current_editor,
    current_principal,
    current_viewer,
)
from mcpgw.app import create_app
from mcpgw.crypto import Vault
from mcpgw.settings import Settings

#: Reachable without a session, because they are how one gets a session.
PUBLIC = {
    ("GET", "/api/auth/state"),
    ("POST", "/api/auth/setup"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/oidc/start"),
    ("GET", "/api/auth/oidc/callback"),
}
#: Not a GET, but changes nothing: Try it explains a decision without calling anything.
VIEWER_POSTS = {("POST", "/api/try")}
#: Where admin keys work, and nothing else does: ``mcpgw apply``, ``propose``, ``export``.
#: Each checks the key's source and permission itself.
PIPELINE = {
    ("POST", "/api/apply"),
    ("POST", "/api/propose"),
    ("GET", "/api/export"),
    ("GET", "/api/whoami"),
}


def _calls(dependant) -> set:
    """Every dependency a route runs, at any depth."""
    out = set()
    for sub in dependant.dependencies:
        out.add(sub.call)
        out |= _calls(sub)
    return out


@pytest.fixture(scope="module")
def routes(tmp_path_factory):
    keys = tmp_path_factory.mktemp("keys") / "keys"
    keys.write_text(Vault.new_key() + "\n")
    settings = Settings(
        database_url="postgresql://nobody@127.0.0.1:1/none",  # never connected to
        encryption_keys_file=keys,
        oidc_issuer="https://login.example.com/realms/acme",
        oidc_preset="keycloak",
        ui_oidc_client_id="console",
        admin_groups=["/admins"],
    )
    app = create_app(settings)
    out = []
    # FastAPI's supported way to list routes with their full paths, through
    # every included router.
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        if isinstance(route, APIRoute) and (context.path or "").startswith("/api/"):
            for method in (context.methods or set()) - {"HEAD"}:
                out.append((method, context.path, _calls(route.dependant)))
    return out


def test_the_walk_finds_the_whole_api(routes):
    paths = {(m, p) for m, p, _ in routes}
    assert PUBLIC <= paths and VIEWER_POSTS <= paths and PIPELINE <= paths
    assert ("POST", "/api/approvals/{definition_id}/approve") in paths
    assert ("DELETE", "/api/servers/{name}") in paths
    assert ("PUT", "/api/apps/{name}/rules") in paths
    assert len(routes) > 45


def test_every_change_needs_an_editor(routes):
    missing = [
        f"{method} {path}"
        for method, path, calls in routes
        if method != "GET"
        and (method, path) not in PUBLIC | VIEWER_POSTS
        and current_editor not in calls
        and current_admin_key not in calls
    ]
    assert missing == [], f"these routes change things without current_editor: {missing}"


def test_every_read_needs_a_login(routes):
    missing = [
        f"{method} {path}"
        for method, path, calls in routes
        if (method, path) not in PUBLIC
        and not calls & {current_viewer, current_editor, current_admin_key}
    ]
    assert missing == [], f"these routes need current_viewer: {missing}"
    # And both roles go through the one place that reads the session cookie.
    assert all(current_principal in calls for m, p, calls in routes if (m, p) not in PUBLIC)


def test_running_a_tool_from_try_it_is_a_change(routes):
    """Explaining is a read; running calls the tool, so it is its own route and needs an editor."""
    calls = {(m, p): c for m, p, c in routes}
    assert ("POST", "/api/try/run") not in VIEWER_POSTS | PIPELINE
    assert current_editor in calls[("POST", "/api/try/run")]


def test_viewer_posts_really_are_reads(routes):
    """The exceptions don't get an editor check by mistake, nor lose the viewer one."""
    for method, path, calls in routes:
        if (method, path) in VIEWER_POSTS:
            assert current_viewer in calls and current_editor not in calls


def test_admin_keys_reach_only_the_pipeline_endpoints(routes):
    """Exactly the pipeline routes take an admin key, and they take nothing else."""
    taking_keys = {(m, p) for m, p, calls in routes if current_admin_key in calls}
    assert taking_keys == PIPELINE
    for method, path, calls in routes:
        if (method, path) in PIPELINE:
            assert not calls & {current_viewer, current_editor}, f"{method} {path}"
        elif (method, path) not in PUBLIC:
            # Every UI route goes through a check that refuses admin keys.
            assert calls & {current_viewer, current_editor}, f"{method} {path}"


def _principal(method: str, role: str = "admin") -> Principal:
    return Principal(
        name=f"{method} principal",
        role=role,
        method=method,
        source="team-a" if method == "admin_key" else None,
        permissions=frozenset({"apply"}) if method == "admin_key" else frozenset(),
    )


async def test_the_ui_checks_refuse_admin_keys_and_the_pipeline_check_refuses_logins():
    key = _principal("admin_key")
    for check in (current_viewer, current_editor):
        with pytest.raises(HTTPException) as refused:
            await check(key)
        assert refused.value.status_code == 403
        assert "only for mcpgw apply, propose and export" in refused.value.detail
    for method in ("password", "oidc"):
        login = _principal(method)
        assert await current_viewer(login) is login
        assert await current_editor(login) is login
        with pytest.raises(HTTPException) as refused:
            await current_admin_key(login)
        assert refused.value.status_code == 401
    assert await current_admin_key(key) is key
    with pytest.raises(HTTPException) as refused:
        await current_editor(_principal("oidc", role="viewer"))
    assert refused.value.status_code == 403


def _request(authorization: str | None) -> SimpleNamespace:
    headers = {"authorization": authorization} if authorization else {}
    state = SimpleNamespace(settings=SimpleNamespace(ui_url="http://localhost:8080"), console=None)
    return SimpleNamespace(
        headers=headers,
        cookies={},
        method="GET",
        app=SimpleNamespace(state=SimpleNamespace(control=state)),
    )


@pytest.mark.parametrize(
    "authorization",
    [
        "Bearer mgw_an-app-key-made-for-mcp",
        "Bearer eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJhcHAifQ.c2ln",
        "Basic bWd3YV86eA==",
        "mgwa_without-the-bearer-scheme",
        None,
    ],
)
async def test_only_a_bearer_admin_key_is_ever_looked_up(monkeypatch, authorization):
    looked_up = []

    async def lookup(session, key):
        looked_up.append(key)

    async def no_cookie(request, session):
        return None

    monkeypatch.setattr(deps, "admin_key", lookup)
    monkeypatch.setattr(deps, "live_session", no_cookie)
    with pytest.raises(HTTPException) as refused:
        await current_principal(_request(authorization), session=None)
    assert refused.value.status_code == 401
    assert looked_up == []
    if authorization:  # the message says where such a header belongs
        assert "only with an admin key" in refused.value.detail


async def test_a_bearer_admin_key_becomes_a_principal_of_its_source(monkeypatch):
    from datetime import UTC, datetime, timedelta

    row = SimpleNamespace(
        id="k1",
        name="ci",
        prefix="mgwa_abc",
        source="team-a",
        permissions=["plan"],
        servers=["docs"],
        expires_at=datetime.now(UTC) + timedelta(days=1),
        last_used_at=None,
    )
    found = {}

    async def lookup(session, key):
        found["key"] = key
        return row if key == "mgwa_the-key" else None

    class Session:
        committed = False

        async def commit(self):
            Session.committed = True

    monkeypatch.setattr(deps, "admin_key", lookup)
    principal = await current_principal(_request("Bearer mgwa_the-key"), session=Session())
    assert found == {"key": "mgwa_the-key"} and Session.committed and row.last_used_at
    assert principal == Principal(
        name="admin key ci (team-a)",
        role="viewer",  # plan only: dry runs
        method="admin_key",
        source="team-a",
        permissions=frozenset({"plan"}),
        servers=("docs",),
        key_id="k1",
        expires_at=row.expires_at,
    )
    row.permissions = ["apply"]
    assert (
        await current_principal(_request("bearer mgwa_the-key"), session=Session())
    ).role == "admin"
    with pytest.raises(HTTPException) as refused:
        await current_principal(_request("Bearer mgwa_unknown"), session=Session())
    assert refused.value.status_code == 401
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(HTTPException) as refused:
        await current_principal(_request("Bearer mgwa_the-key"), session=Session())
    assert "expired" in refused.value.detail
