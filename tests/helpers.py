"""Test helpers: real processes for Postgres, the sample servers and gateway copies.

The ADR (section 22) asks for real Postgres and real MCP servers, not mocks,
and for two gateway copies in every pipeline run. These helpers start them as
separate processes on free ports, so a test exercises the same code paths as
production, including LISTEN/NOTIFY between processes and the token lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx2

ROOT = Path(__file__).resolve().parent.parent
PODMAN = shutil.which("podman") or shutil.which("docker") or "podman"
SAMPLE_CLIENT_SECRET = "test-sample-secret-9f2c"
SAMPLE_DOCS_KEY = "test-docs-key-41d7"
PASSWORD = "correct horse battery staple"


def free_port() -> int:
    """A TCP port nobody listens on right now."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_http(url: str, timeout: float = 30.0) -> None:
    """Wait until ``url`` answers with any status below 500."""
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if httpx2.get(url, timeout=1).status_code < 500:
                return
        except httpx2.HTTPError as error:
            last = error
        time.sleep(0.2)
    raise TimeoutError(f"{url} did not answer within {timeout}s: {last}")


@dataclass
class Proc:
    """A background process whose output goes to a log file we can search."""

    name: str
    args: list[str]
    env: dict[str, str]
    log_path: Path
    process: subprocess.Popen | None = None

    def start(self) -> Proc:
        """Start the process, appending to its log."""
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        log = self.log_path.open("ab")
        self.process = subprocess.Popen(
            self.args,
            env={**os.environ, **self.env},
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=ROOT,
        )
        return self

    def stop(self) -> None:
        """Stop gracefully, then kill."""
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(5)

    def output(self) -> str:
        """Everything the process printed so far."""
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""


class Postgres:
    """A throwaway Postgres container, or an existing server from MCPGW_TEST_DATABASE_URL."""

    def __init__(self) -> None:
        self.container: str | None = None
        self.base_url = os.environ.get("MCPGW_TEST_DATABASE_URL")
        if not self.base_url:
            port = free_port()
            self.container = f"mcpgw-test-pg-{uuid.uuid4().hex[:8]}"
            subprocess.run(
                [
                    PODMAN,
                    "run",
                    "-d",
                    "--rm",
                    "--name",
                    self.container,
                    "-e",
                    "POSTGRES_PASSWORD=test",
                    "-e",
                    "POSTGRES_USER=mcpgw",
                    "-e",
                    "POSTGRES_DB=mcpgw",
                    "-p",
                    f"127.0.0.1:{port}:5432",
                    "docker.io/library/postgres:18-alpine",
                ],
                check=True,
                capture_output=True,
            )
            self.base_url = f"postgresql://mcpgw:test@127.0.0.1:{port}/mcpgw"
            self._wait()

    def _wait(self) -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            ok = subprocess.run(
                [
                    PODMAN,
                    "exec",
                    self.container,
                    "pg_isready",
                    "-U",
                    "mcpgw",
                    "-d",
                    "mcpgw",
                ],
                capture_output=True,
            )
            if ok.returncode == 0:
                with contextlib.suppress(Exception):
                    self.sql("SELECT 1")
                    return
            time.sleep(0.5)
        raise TimeoutError("Postgres did not start")

    def sql(self, statement: str, db: str = "mcpgw") -> str:
        """Run one SQL statement with psql inside the container (or via asyncpg)."""
        if self.container:
            out = subprocess.run(
                [
                    PODMAN,
                    "exec",
                    self.container,
                    "psql",
                    "-U",
                    "mcpgw",
                    "-d",
                    db,
                    "-tAc",
                    statement,
                ],
                capture_output=True,
                text=True,
            )
            if out.returncode:
                raise RuntimeError(out.stderr)
            return out.stdout.strip()
        import asyncpg

        async def run():
            conn = await asyncpg.connect(self.url(db))
            try:
                rows = await conn.fetch(statement)
                return "\n".join("|".join(str(v) for v in r.values()) for r in rows)
            finally:
                await conn.close()

        return asyncio.run(run())

    def url(self, db: str) -> str:
        """The address of database ``db`` on this server."""
        return self.base_url.rsplit("/", 1)[0] + "/" + db

    def new_database(self) -> str:
        """Create an empty database and return its address."""
        name = f"t_{uuid.uuid4().hex[:10]}"
        self.sql(f"CREATE DATABASE {name}")
        return self.url(name)

    def pause(self) -> None:
        """Freeze the database (connections hang, like a network outage)."""
        subprocess.run(
            [PODMAN, "pause", self.container],
            check=True,
            capture_output=True,
        )

    def unpause(self) -> None:
        """Unfreeze the database."""
        subprocess.run(
            [PODMAN, "unpause", self.container],
            check=True,
            capture_output=True,
        )

    def close(self) -> None:
        """Remove the container."""
        if self.container:
            subprocess.run([PODMAN, "rm", "-f", "-v", self.container], capture_output=True)


@dataclass
class Samples:
    """The three sample servers, on free ports."""

    logs: Path
    procs: list[Proc] = field(default_factory=list)
    tokens_port: int = 0
    tickets_port: int = 0
    docs_port: int = 0

    def start(self) -> Samples:
        """Start the token service, the ticket server and the docs server."""
        self.tokens_port, self.tickets_port, self.docs_port = free_port(), free_port(), free_port()
        env = {
            "SAMPLE_CLIENT_ID": "support-platform",
            "SAMPLE_CLIENT_SECRET": SAMPLE_CLIENT_SECRET,
            "SAMPLE_DOCS_KEY": SAMPLE_DOCS_KEY,
            "SAMPLE_TEST_HOOKS": "1",
            "SAMPLE_TOKENS_URL": f"http://127.0.0.1:{self.tokens_port}",
            "HOST": "127.0.0.1",
            "SAMPLE_TOKEN_LIFETIME": "120",
        }
        for name, port in (
            ("tokens", self.tokens_port),
            ("tickets", self.tickets_port),
            ("docs", self.docs_port),
        ):
            self.procs.append(
                Proc(
                    name,
                    [sys.executable, f"samples/{name}.py"],
                    {**env, "PORT": str(port)},
                    self.logs / f"{name}.log",
                ).start()
            )
        wait_http(f"http://127.0.0.1:{self.tokens_port}/stats")
        wait_http(f"http://127.0.0.1:{self.tickets_port}/mcp")
        wait_http(f"http://127.0.0.1:{self.docs_port}/mcp")
        return self

    @property
    def tokens(self) -> str:
        """Base address of the token service."""
        return f"http://127.0.0.1:{self.tokens_port}"

    def token_stats(self) -> dict:
        """How many tokens the token service issued."""
        return httpx2.get(f"{self.tokens}/stats").json()

    def control_tokens(self, **body) -> dict:
        """Change the token service's behaviour (fail, lifetime, revoke_all, reset_stats)."""
        return httpx2.post(f"{self.tokens}/control", json=body).json()

    def change_description(self, suffix: str) -> None:
        """Change get_ticket's description on the ticket server."""
        httpx2.post(f"http://127.0.0.1:{self.tickets_port}/control", json={"suffix": suffix})

    def stop(self) -> None:
        """Stop all three."""
        for p in self.procs:
            p.stop()


def tickets_body(samples: Samples, name: str = "tickets", **extra) -> dict:
    """A POST /api/servers body for the ticket sample with a service-token sign-in."""
    return {
        "name": name,
        "url": f"http://127.0.0.1:{samples.tickets_port}/mcp",
        "title": "Ticket server",
        "owner": "support-platform",
        "allow_http": True,
        "sign_in": {
            "mode": "new",
            "name": f"{name}-token",
            "type": "service_token",
            "settings": {
                "token_url": f"{samples.tokens}/oauth/token",
                "client_id": "support-platform",
                "send_credentials": "headers",
                "credential_names": {"id": "X-Client-Id", "secret": "X-Client-Secret"},
                "response": {"token": "serviceAccessToken", "expires_in": "expires_in"},
            },
            "secrets": {"client_secret": SAMPLE_CLIENT_SECRET},
        },
        **extra,
    }


def docs_body(samples: Samples, name: str = "docs") -> dict:
    """A POST /api/servers body for the docs sample with a fixed key."""
    return {
        "name": name,
        "url": f"http://127.0.0.1:{samples.docs_port}/mcp",
        "allow_http": True,
        "sign_in": {
            "mode": "new",
            "name": f"{name}-key",
            "type": "fixed",
            "settings": {"header": "X-Api-Key", "prefix": ""},
            "secrets": {"value": SAMPLE_DOCS_KEY},
        },
    }


@dataclass
class Stack:
    """A database, two gateway copies (one ``all``, one ``gateway``) and an admin client."""

    pg: Postgres
    logs: Path
    extra_env: dict[str, str] = field(default_factory=dict)
    db_url: str = ""
    copies: list[Proc] = field(default_factory=list)
    ports: list[int] = field(default_factory=list)
    admin: httpx2.Client | None = None
    keys_file: Path | None = None
    #: The program each copy runs, instead of ``python -m mcpgw.cli serve``.
    command: list[str] | None = None

    def env(self, role: str, port: int, copy: str) -> dict[str, str]:
        """The environment of one gateway copy."""
        return {
            "MCPGW_DATABASE_URL": self.db_url,
            "MCPGW_ENCRYPTION_KEYS_FILE": str(self.keys_file),
            "MCPGW_ROLE": role,
            "MCPGW_PORT": str(port),
            "MCPGW_HOST": "127.0.0.1",
            "MCPGW_PUBLIC_URL": f"http://localhost:{self.ports[0]}",
            "MCPGW_ALLOWED_HOSTS": ",".join(f"localhost:{p}" for p in self.ports)
            + ","
            + ",".join(f"127.0.0.1:{p}" for p in self.ports),
            "MCPGW_COPY_ID": copy,
            "MCPGW_HEALTH_INTERVAL": "2s",
            "MCPGW_RELOAD_INTERVAL": "2s",
            # Stopping a copy shouldn't wait in every test; test_shutdown sets its own.
            "MCPGW_DRAIN": "0s",
            **self.extra_env,
        }

    def start(self, copies: int = 2, roles: list[str] | None = None) -> Stack:
        """Create a fresh database and start the gateway copies.

        ``roles`` overrides the default (``all``, then ``gateway``); the first
        copy must run control, because the admin client logs in there.
        """
        from mcpgw.crypto import Vault

        self.db_url = self.db_url or self.pg.new_database()
        self.logs.mkdir(parents=True, exist_ok=True)
        if self.keys_file is None:
            self.keys_file = self.logs / "keys"
            self.keys_file.write_text(Vault.new_key() + "\n")
        self.ports = [free_port() for _ in range(copies)]
        for i, port in enumerate(self.ports):
            role = roles[i] if roles else ("all" if i == 0 else "gateway")
            proc = Proc(
                f"gw{i + 1}",
                self.command or [sys.executable, "-m", "mcpgw.cli", "serve"],
                self.env(role, port, f"gw{i + 1}"),
                self.logs / f"gw{i + 1}.log",
            )
            self.copies.append(proc.start())
            try:
                wait_http(f"http://127.0.0.1:{port}/readyz", timeout=40)
            except TimeoutError:
                raise RuntimeError(f"{proc.name} didn't start:\n{proc.output()[-3000:]}") from None
        self._login()
        return self

    def restart_copy(self, index: int) -> None:
        """Restart one copy in place (same port and settings)."""
        proc = self.copies[index]
        proc.stop()
        proc.start()
        wait_http(f"http://127.0.0.1:{self.ports[index]}/readyz", timeout=40)

    def _login(self) -> None:
        # Every control copy prints a link at first start, and each new one cancels
        # the one before, so try the newest link of every copy.
        links = [
            found[-1]
            for copy in reversed(self.copies)
            if (found := re.findall(r"setup#token=([A-Za-z0-9_\-]+)", copy.output()))
        ]
        self.admin = httpx2.Client(base_url=self.url(0), headers={"x-mcpgw-csrf": "1"}, timeout=30)
        for link in links:
            r = self.admin.post("/api/auth/setup", json={"token": link, "password": PASSWORD})
            if r.status_code == 200:
                return
        r = self.admin.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
        r.raise_for_status()

    def url(self, index: int = 0) -> str:
        """Base address of a copy, with the host name the gateway expects."""
        return f"http://localhost:{self.ports[index]}"

    def mcp(self, index: int = 0) -> str:
        """The /mcp address of a copy."""
        return f"{self.url(index)}/mcp"

    def output(self) -> str:
        """Everything all copies printed."""
        return "\n".join(p.output() for p in self.copies)

    def stop(self) -> None:
        """Stop all copies."""
        if self.admin:
            self.admin.close()
        for p in self.copies:
            p.stop()

    # -- admin shortcuts -------------------------------------------------------------

    def api(self, method: str, path: str, **kw) -> httpx2.Response:
        """Call the admin API as the logged-in admin."""
        return self.admin.request(method, path, **kw)

    def add_server(self, body: dict, *, approve: bool = True, on: bool = True) -> dict:
        """Add a server, test it, approve its tools and switch it on."""
        r = self.api("POST", "/api/servers", json=body)
        assert r.status_code == 201, r.text
        test = self.api("POST", f"/api/servers/{body['name']}/test").json()
        assert test["ok"], test
        if approve:
            self.approve_all(body["name"])
        if on:
            assert (
                self.api("PATCH", f"/api/servers/{body['name']}", json={"state": "on"}).status_code
                == 200
            )
        return test

    def approve_all(self, server: str | None = None) -> int:
        """Approve every pending definition (of one server)."""
        pending = self.api("GET", "/api/approvals").json()
        n = 0
        for item in pending:
            if server is None or item["server"] == server:
                r = self.api(
                    "POST",
                    f"/api/approvals/{item['id']}/approve",
                    json={"confirm_hidden_characters": True},
                )
                assert r.status_code == 200, r.text
                n += 1
        return n

    def add_app(self, name: str, rules: list[dict], **extra) -> str:
        """Create an app and return its key."""
        r = self.api("POST", "/api/apps", json={"name": name, "rules": rules, **extra})
        assert r.status_code == 201, r.text
        key = r.json()["key"]
        self.wait_for_key(key)
        return key

    def wait_for_key(self, key: str, timeout: float = 10.0) -> None:
        """Wait until every copy has the new key in its snapshot (usually a few ms)."""
        deadline = time.monotonic() + timeout
        for port in self.ports:
            while True:
                r = httpx2.post(
                    f"http://localhost:{port}/mcp/",
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    },
                    json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                )
                if r.status_code != 401:
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError(f"copy on {port} never accepted the new key")
                time.sleep(0.05)


async def eventually(check, timeout: float = 10.0, interval: float = 0.2):  # noqa: ASYNC109
    """Retry an async check until it returns a truthy value or the time is up."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = await check()
            if last:
                return last
        except Exception as error:
            last = error
        await asyncio.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s; last: {last!r}")
