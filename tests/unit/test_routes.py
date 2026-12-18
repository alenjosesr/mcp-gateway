"""Every route of the admin API says who may use it (ADR section 15, "Who can do what").

This walks the real FastAPI app, so a route added later can't forget its
check: every change (POST, PUT, PATCH, DELETE) needs ``current_editor``, every
read needs at least ``current_viewer``. The few exceptions are listed here by
name, each with its reason, so adding one is a visible decision in review.
The integration test ``tests/integration/test_console_login.py`` then calls
every changing route as a real viewer and expects 403.
"""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute, iter_route_contexts

from mcpgw.api.deps import current_editor, current_principal, current_viewer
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
    assert PUBLIC <= paths and VIEWER_POSTS <= paths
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
    ]
    assert missing == [], f"these routes change things without current_editor: {missing}"


def test_every_read_needs_a_login(routes):
    missing = [
        f"{method} {path}"
        for method, path, calls in routes
        if (method, path) not in PUBLIC and not calls & {current_viewer, current_editor}
    ]
    assert missing == [], f"these routes need current_viewer: {missing}"
    # And both roles go through the one place that reads the session cookie.
    assert all(current_principal in calls for m, p, calls in routes if (m, p) not in PUBLIC)


def test_viewer_posts_really_are_reads(routes):
    """The exceptions don't get an editor check by mistake, nor lose the viewer one."""
    for method, path, calls in routes:
        if (method, path) in VIEWER_POSTS:
            assert current_viewer in calls and current_editor not in calls
