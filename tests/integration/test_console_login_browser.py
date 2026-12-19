"""Company login for the console in a real browser: Chrome, the built UI and a real Keycloak.

``test_console_login.py`` checks the flow without a browser. This one checks
what only a browser decides: that its cookie rules carry the sign-in through
(the Lax flow cookie on the way back from Keycloak, the Strict session cookie
right after), and that the UI shows each role what it should.

It needs the built UI (``make ui``) and Google Chrome; without either it is
skipped. Playwright drives the installed Chrome, so nothing is downloaded.
"""

from __future__ import annotations

import pytest

from mcpgw.app import UI_DIR
from tests.conftest import LOGS
from tests.helpers import PASSWORD, Stack, tickets_body
from tests.integration.test_console_login import console_env
from tests.keycloak import Keycloak

pytestmark = pytest.mark.skipif(
    not (UI_DIR / "index.html").exists(), reason="the UI isn't built (make ui)"
)

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def keycloak():
    kc = Keycloak()
    yield kc
    kc.close()


@pytest.fixture(scope="module")
def stack(pg, samples, keycloak):
    s = Stack(pg, LOGS / "test_console_login_browser", extra_env=console_env(keycloak))
    s.start(copies=1)
    try:
        s.add_server(tickets_body(samples))
        yield s
    finally:
        s.stop()


@pytest.fixture(scope="module")
def chrome():
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome", headless=True)
        except Exception as error:  # any launch failure means "no Chrome here"
            pytest.skip(f"Google Chrome can't be started: {error}")
        yield browser
        browser.close()


def sign_in(chrome, stack, kc, username: str):
    """A fresh browser profile, signed in with the company login as ``username``."""
    context = chrome.new_context()
    page = context.new_page()
    page.goto(stack.url() + "/")
    page.get_by_role("link", name="Sign in with Acme").click()
    page.wait_for_url(f"{kc.url}/**")
    page.locator("#username").fill(username)
    page.locator("#password").fill(kc.password)
    page.locator("#kc-login").click()
    page.wait_for_url(f"{stack.url()}/**")
    return context, page


def test_admin_signs_in_sees_their_name_and_logs_out(chrome, stack, keycloak):
    expect = sync_api.expect
    context, page = sign_in(chrome, stack, keycloak, "carol")
    try:
        expect(page.get_by_role("heading", name="Overview")).to_be_visible()
        sidebar = page.get_by_role("complementary", name="Main")
        expect(sidebar.get_by_text("Carol Test")).to_be_visible()
        expect(sidebar.get_by_text("Admin", exact=True)).to_be_visible()
        page.goto(stack.url() + "/servers")
        expect(page.get_by_role("link", name="Add a server")).to_be_visible()
        # Logging out ends the console session and goes to Keycloak's logout.
        sidebar.get_by_role("button", name="Log out").click()
        page.wait_for_url(f"{keycloak.url}/**")
        confirm = page.locator("#kc-logout")
        if confirm.count():  # Keycloak asks to confirm without an ID token hint
            confirm.click()
        page.wait_for_url(f"{stack.url()}/login")
        expect(page.get_by_role("link", name="Sign in with Acme")).to_be_visible()
        assert page.request.get(stack.url() + "/api/servers").status == 401
    finally:
        context.close()


def test_viewer_sees_everything_and_can_change_nothing(chrome, stack, keycloak):
    expect = sync_api.expect
    context, page = sign_in(chrome, stack, keycloak, "dave")
    try:
        sidebar = page.get_by_role("complementary", name="Main")
        expect(sidebar.get_by_text("Dave Test")).to_be_visible()
        expect(sidebar.get_by_text("Viewer", exact=True)).to_be_visible()
        page.goto(stack.url() + "/servers")
        expect(page.get_by_role("link", name="tickets")).to_be_visible()
        expect(page.get_by_role("link", name="Add a server")).to_have_count(0)
        page.goto(stack.url() + "/servers/tickets")
        # The header button and the one in the danger zone at the foot of the page.
        for name in ("Delete", "Delete this server…"):
            delete = page.get_by_role("button", name=name, exact=True)
            expect(delete).to_have_attribute("aria-disabled", "true")
            expect(delete).to_have_attribute("title", "Viewers can't change this")
        expect(page.get_by_role("switch", name="tickets switched on")).to_have_attribute(
            "aria-disabled", "true"
        )
    finally:
        context.close()


def test_no_access_gets_the_friendly_page(chrome, stack, keycloak):
    expect = sync_api.expect
    context, page = sign_in(chrome, stack, keycloak, "bob")
    try:
        expect(page.get_by_text("You don't have access to this console yet")).to_be_visible()
        assert page.url.endswith("/login?error=no-access")
        assert not [c for c in context.cookies() if c["name"] == "mcpgw_session"]
    finally:
        context.close()


def test_local_admin_link_is_on_the_login_page(chrome, stack):
    expect = sync_api.expect
    context = chrome.new_context()
    page = context.new_page()
    try:
        page.goto(stack.url() + "/")
        page.get_by_role("button", name="Local admin").click()
        page.get_by_label("Password").fill(PASSWORD)
        page.get_by_role("button", name="Log in").click()
        expect(page.get_by_role("heading", name="Overview")).to_be_visible()
        expect(
            page.get_by_role("complementary", name="Main").get_by_text("Local admin")
        ).to_be_visible()
    finally:
        context.close()
