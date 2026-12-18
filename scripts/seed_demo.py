"""Fill a running local setup with a realistic demo: servers, approvals, apps and calls.

Run by ``make demo`` after ``podman compose up``. Safe to run again: it only adds
what is missing. Everything goes through the same admin API and ``/mcp`` that a
person and an app would use, so the demo is also a smoke test.

What you get:

- the ``tickets`` sample (client ID and secret swapped for a short-lived token)
  and the ``docs`` sample (a fixed API key), tested and switched on;
- every read-only tool approved, ``delete_ticket`` left waiting for review, so
  *Needs you* has something to show;
- three apps: ``support-assistant`` (tickets and docs), ``docs-bot`` (docs only)
  and ``release-notes`` (created, never connected);
- a few dozen real calls, some of them refused, for Activity and the charts.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx2
from fastmcp import Client
from fastmcp.exceptions import ToolError

ROOT = Path(__file__).resolve().parent.parent
KEYS_FILE = ROOT / ".local" / "demo-keys.json"  # git-ignored
APPS = [
    {
        "name": "support-assistant",
        "title": "Support assistant",
        "owner": "support-platform",
        "rules": [
            {"server": "tickets", "tools": ["search_tickets", "get_ticket", "create_ticket"]},
            {"server": "docs", "tools": "all-approved"},
        ],
    },
    {
        "name": "docs-bot",
        "title": "Docs bot",
        "owner": "docs-team",
        "rules": [{"server": "docs", "tools": "all-approved"}],
    },
    {
        "name": "release-notes",
        "title": "Release notes writer",
        "owner": "platform",
        "rules": [{"server": "tickets", "tools": ["search_tickets"]}],
    },
]
HOLD_FOR_REVIEW = {"delete_ticket"}


def say(text: str) -> None:
    """One line of progress."""
    print(f"  {text}", flush=True)


class Admin:
    """The admin API, logged in."""

    def __init__(self, base: str, password: str, compose: list[str]):
        self.http = httpx2.Client(base_url=base, headers={"x-mcpgw-csrf": "1"}, timeout=60)
        self.password = password
        self.compose = compose

    def call(self, method: str, path: str, **kw) -> httpx2.Response:
        """One API call; stops the script with the API's own message on an error."""
        r = self.http.request(method, path, **kw)
        if r.status_code >= 400:
            sys.exit(f"{method} {path} failed ({r.status_code}): {r.text}")
        return r

    def log_in(self) -> None:
        """Set the password on first run, otherwise log in with it."""
        if self.http.get("/api/auth/state").json()["setup_needed"]:
            out = subprocess.run(
                [*self.compose, "exec", "-T", "gateway", "mcpgw", "admin-link"],
                capture_output=True,
                text=True,
                check=True,
                cwd=ROOT,
            ).stdout
            token = re.search(r"token=([A-Za-z0-9_\-]+)", out).group(1)
            self.call("POST", "/api/auth/setup", json={"token": token, "password": self.password})
            say("set the admin password")
            return
        r = self.http.post("/api/auth/login", json={"username": "admin", "password": self.password})
        if r.status_code != 200:
            sys.exit(
                "The admin password was set before and isn't the demo password. "
                "Use `make admin-link` to set it again, or `make down` with `-v` to start over."
            )
        say("logged in")


def add_servers(admin: Admin) -> None:
    """Add, test, approve and switch on each sample the local setup offers."""
    samples = admin.call("GET", "/api/overview").json()["samples"]
    for sample in samples:
        name = sample["name"]
        if admin.http.get(f"/api/servers/{name}").status_code == 404:
            admin.call("POST", "/api/servers", json=sample)
            say(f"added {name}")
        test = admin.call("POST", f"/api/servers/{name}/test").json()
        if not test["ok"]:
            sys.exit(f"{name} doesn't work: {json.dumps(test['steps'], indent=2)}")
        say(f"tested {name}: {len(test['tools'])} tools")
    for item in admin.call("GET", "/api/approvals").json():
        if item["tool"] in HOLD_FOR_REVIEW:
            continue
        admin.call(
            "POST",
            f"/api/approvals/{item['id']}/approve",
            json={"confirm_hidden_characters": False},
        )
        say(f"approved {item['server']} · {item['tool']}")
    for sample in samples:
        admin.call("PATCH", f"/api/servers/{sample['name']}", json={"state": "on"})


def add_apps(admin: Admin) -> dict[str, str]:
    """Create the demo apps; keys are kept in .local/ so a second run can call too."""
    keys = json.loads(KEYS_FILE.read_text()) if KEYS_FILE.exists() else {}
    existing = {a["name"] for a in admin.call("GET", "/api/apps").json()}
    for app in APPS:
        if app["name"] in existing:
            continue
        keys[app["name"]] = admin.call("POST", "/api/apps", json=app).json()["key"]
        say(f"created app {app['name']}")
    KEYS_FILE.parent.mkdir(exist_ok=True)
    KEYS_FILE.write_text(json.dumps(keys, indent=2))
    KEYS_FILE.chmod(0o600)
    return keys


async def make_calls(base: str, keys: dict[str, str]) -> None:
    """Real calls through /mcp, as the apps would make them, including refused ones."""
    plan = {
        "support-assistant": [
            ("tickets_search_tickets", {"text": "vpn"}),
            ("tickets_get_ticket", {"number": 1}),
            ("tickets_get_ticket", {"number": 2}),
            ("tickets_get_ticket", {"number": 3}),
            ("docs_search_docs", {"text": "laptop"}),
            ("docs_get_page", {"name": "vpn"}),
            ("tickets_create_ticket", {"title": "Monitor flickers"}),
            ("tickets_delete_ticket", {"number": 3}),  # not allowed: refused
        ],
        "docs-bot": [
            ("docs_get_page", {"name": "printers"}),
            ("docs_search_docs", {"text": "floor"}),
            ("tickets_get_ticket", {"number": 1}),  # not allowed: refused
        ],
    }
    for app, calls in plan.items():
        key = keys.get(app)
        if not key:
            continue
        deadline = time.monotonic() + 15
        while True:  # a new key reaches every copy within a second or so
            try:
                async with Client(f"{base}/mcp", auth=key) as client:
                    ok = refused = 0
                    for _ in range(3):
                        for tool, args in random.sample(calls, len(calls)):
                            try:
                                await client.call_tool(tool, args)
                                ok += 1
                            except ToolError:
                                refused += 1
                say(f"{app}: {ok} calls, {refused} refused")
                break
            except Exception:
                if time.monotonic() > deadline:
                    raise
                await asyncio.sleep(1)


def main() -> None:
    """Seed the demo and print how to open it."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=os.environ.get("DEMO_URL", "http://localhost:8080"))
    parser.add_argument("--password", default=os.environ.get("DEMO_PASSWORD", "mcp-gateway-demo"))
    args = parser.parse_args()
    compose = os.environ.get("MCPGW_COMPOSE", "podman compose").split()
    base = args.url.rstrip("/")

    print(f"Seeding the demo at {base}")
    for _ in range(60):
        try:
            if httpx2.get(f"{base}/readyz", timeout=2).status_code == 200:
                break
        except httpx2.HTTPError:
            pass
        time.sleep(1)
    else:
        sys.exit(f"No gateway at {base}. Start it with `make up`.")

    admin = Admin(base, args.password, compose)
    admin.log_in()
    add_servers(admin)
    keys = add_apps(admin)
    asyncio.run(make_calls(base, keys))

    key = keys.get("support-assistant", "mgw_... (shown when the app was created)")
    print(f"""
Ready.

  Open      {base}
  Log in    admin / {args.password}

  Connect Claude Code as the support assistant:
    claude mcp add --transport http gateway {base}/mcp \\
      --header "Authorization: Bearer {key}"

  The demo keys are in {KEYS_FILE.relative_to(ROOT)} (local only).
""")


if __name__ == "__main__":
    main()
