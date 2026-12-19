"""Release 2 sign-ins against real processes: client certificates, signed assertions,
token files and the company proxy (ADR section 8).

The stack here has its own secrets folder and a company proxy (a tiny forward
proxy in this process). The docs sample runs a second time over HTTPS and
demands a client certificate. Every key and certificate is made at test time.
"""

from __future__ import annotations

import select
import socket
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from tests.certs import Authority, ec_key, key_pem, public_pem, rsa_key
from tests.conftest import LOGS
from tests.helpers import SAMPLE_DOCS_KEY, Proc, Stack, docs_body, free_port

pytestmark = pytest.mark.asyncio(loop_scope="session")

PUBLIC_NAME = "docs.public.test"  # in no DNS: only the proxy knows where it is


@dataclass
class ForwardProxy:
    """A company proxy: tunnels ``CONNECT host:port`` and remembers every target.

    It knows ``PUBLIC_NAME`` (the gateway can't resolve it) and refuses
    everything else, so a request that bypasses it can't succeed by accident.
    """

    known: dict[str, str]
    targets: list[str] = field(default_factory=list)

    def start(self) -> str:
        self.listener = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self._accept, daemon=True).start()
        return f"http://127.0.0.1:{self.listener.getsockname()[1]}"

    def _accept(self) -> None:
        while True:
            conn, _ = self.listener.accept()
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                head += chunk
            method, target, _ = head.split(b"\r\n", 1)[0].decode().split(" ", 2)
            self.targets.append(f"{method} {target}")
            host, _, port = target.rpartition(":")
            if method != "CONNECT" or host not in self.known:
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            with socket.create_connection((self.known[host], int(port))) as upstream:
                conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                self._pump(conn, upstream)

    @staticmethod
    def _pump(a: socket.socket, b: socket.socket) -> None:
        while True:
            ready, _, _ = select.select([a, b], [], [], 30)
            if not ready:
                return
            for s in ready:
                try:
                    data = s.recv(65536)
                    if not data:
                        return
                    (b if s is a else a).sendall(data)
                except OSError:  # one side hung up
                    return


@dataclass
class Setup:
    """The stack, the folder it reads secrets from, and the parts of the mTLS world."""

    stack: Stack
    secrets: Path
    proxy: ForwardProxy
    ca: Authority
    client: object
    stranger: object
    mtls_port: int


def kubernetes_secret(folder: Path, files: dict[str, str], version: str) -> None:
    """Write files the way Kubernetes does: a new folder, then ``..data`` switched to it."""
    folder.mkdir(parents=True, exist_ok=True)
    data = folder / f"..{version}"
    data.mkdir()
    for name, text in files.items():
        (data / name).write_text(text)
    (folder / "..data_tmp").symlink_to(data.name)
    (folder / "..data_tmp").rename(folder / "..data")
    for name in files:
        if not (folder / name).is_symlink():
            (folder / name).symlink_to(f"..data/{name}")


@pytest.fixture(scope="module")
def setup(pg, samples):
    logs = LOGS / "test_sign_in_types"
    work = Path(tempfile.mkdtemp(prefix="mcpgw-r2-"))
    secrets = work / "secrets"
    secrets.mkdir()
    ca = Authority("docs authority")
    served = ca.issue("docs", server_names=["127.0.0.1", "localhost", PUBLIC_NAME])
    client = ca.issue("gateway", client=True)
    stranger = Authority("someone else").issue("gateway", client=True)
    (work / "server.crt").write_text(served.cert)
    (work / "server.key").write_text(served.key)
    (work / "clients-ca.crt").write_text(ca.pem)
    kubernetes_secret(secrets / "docs", {"tls.crt": client.cert, "tls.key": client.key}, "v1")
    port = free_port()
    docs = Proc(
        "docs-mtls",
        [sys.executable, "samples/docs.py"],
        {
            "SAMPLE_DOCS_KEY": SAMPLE_DOCS_KEY,
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "SAMPLE_TLS_CERT": str(work / "server.crt"),
            "SAMPLE_TLS_KEY": str(work / "server.key"),
            "SAMPLE_TLS_CLIENT_CA": str(work / "clients-ca.crt"),
            "SAMPLE_ALLOWED_HOSTS": f"127.0.0.1:{port},{PUBLIC_NAME}:{port}",
        },
        logs / "docs-mtls.log",
    ).start()
    proxy = ForwardProxy({PUBLIC_NAME: "127.0.0.1"})
    stack = Stack(
        pg, logs, extra_env={"MCPGW_SECRETS_DIR": str(secrets), "MCPGW_PROXY": proxy.start()}
    )
    try:
        _wait_tls(port)
        stack.start()
        yield Setup(stack, secrets, proxy, ca, client, stranger, port)
    finally:
        stack.stop()
        docs.stop()


def _wait_tls(port: int) -> None:
    """Wait until the HTTPS sample accepts connections (it refuses requests without a cert)."""
    for _ in range(150):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError("the mTLS docs sample didn't start")


def _docs_body(setup: Setup, name: str, url: str, **settings) -> dict:
    return {
        "name": name,
        "url": url,
        "sign_in": {
            "mode": "new",
            "name": f"{name}-sign-in",
            "type": "fixed",
            "settings": {"header": "X-Api-Key", "prefix": "", "ca_pem": setup.ca.pem, **settings},
            "secrets": {"value": SAMPLE_DOCS_KEY},
        },
    }


async def _search(stack: Stack, key: str, tool: str, copy: int = 0):
    async with Client(stack.mcp(copy), auth=key) as c:
        return await c.call_tool(tool, {"text": "VPN"})


# -- client certificates ----------------------------------------------------------------------


async def test_a_server_that_checks_who_connects_needs_the_right_client_certificate(setup):
    stack = setup.stack
    url = f"https://127.0.0.1:{setup.mtls_port}/mcp"

    def test_with(name: str, **settings) -> dict:
        secrets = settings.pop("secrets", {})
        body = _docs_body(setup, name, url, **settings)
        body["sign_in"]["secrets"].update(secrets)
        assert stack.api("POST", "/api/servers", json=body).status_code == 201
        return stack.api("POST", f"/api/servers/{name}/test").json()

    without = test_with("mtls-none")
    assert not without["ok"]
    assert "client certificate" in without["steps"][-1]["text"], without
    assert "Add the client certificate" in without["steps"][-1]["hint"]
    wrong = test_with(
        "mtls-wrong",
        client_cert_pem=setup.stranger.cert,
        secrets={"client_key": setup.stranger.key},
    )
    assert not wrong["ok"]
    assert "client certificate" in wrong["steps"][-1]["text"], wrong
    detail = stack.api("GET", "/api/servers/mtls-wrong").json()
    assert detail["status"] == "sign_in_failed", detail

    pasted = _docs_body(setup, "mtls-pasted", url, client_cert_pem=setup.client.cert)
    pasted["sign_in"]["secrets"]["client_key"] = setup.client.key
    stack.add_server(pasted)
    files = _docs_body(
        setup,
        "mtls-files",
        url,
        client_cert_file="docs/tls.crt",
        client_key_file="docs/tls.key",
    )
    stack.add_server(files)
    key = stack.add_app(
        "mtls-app",
        [
            {"server": "mtls-pasted", "tools": "all-approved"},
            {"server": "mtls-files", "tools": "all-approved"},
        ],
    )
    for copy in (0, 1):
        for server in ("mtls-pasted", "mtls-files"):
            result = await _search(stack, key, f"{server}_search_docs", copy)
            assert result.data == ["vpn"]

    listed = stack.api("GET", "/api/sign-ins").text
    assert "PRIVATE KEY" not in listed and setup.client.key not in listed
    assert SAMPLE_DOCS_KEY not in listed


async def test_a_client_key_that_does_not_fit_is_refused_on_save(setup):
    body = _docs_body(
        setup,
        "mtls-mismatch",
        f"https://127.0.0.1:{setup.mtls_port}/mcp",
        client_cert_pem=setup.client.cert,
    )
    body["sign_in"]["secrets"]["client_key"] = setup.stranger.key
    answer = setup.stack.api("POST", "/api/servers", json=body)
    assert answer.status_code == 400
    assert answer.json()["detail"] == "The client key doesn't belong to the client certificate."


# -- private_key_jwt ----------------------------------------------------------------------------


@pytest.mark.parametrize(("alg", "make"), [("ES256", ec_key), ("RS256", rsa_key)])
async def test_private_key_jwt_gets_a_token_and_the_call_works(setup, samples, alg, make):
    stack = setup.stack
    key = make()
    client_id = f"gateway-{alg.lower()}"
    samples.control_tokens(jwt_client={"client_id": client_id, "public_key": public_pem(key)})
    name = f"tickets-{alg.lower()}"
    stack.add_server(
        {
            "name": name,
            "url": f"http://127.0.0.1:{samples.tickets_port}/mcp",
            "allow_http": True,
            "sign_in": {
                "mode": "new",
                "name": f"{name}-jwt",
                "type": "service_token",
                "settings": {
                    "token_url": f"{samples.tokens}/oauth/token",
                    "client_id": client_id,
                    "send_credentials": "private_key_jwt",
                    "signing_alg": alg,
                    "send_resource": False,
                },
                "secrets": {"private_key": key_pem(key)},
            },
        }
    )
    app_key = stack.add_app(f"jwt-{alg.lower()}", [{"server": name, "tools": "all-approved"}])
    async with Client(stack.mcp(1), auth=app_key) as c:
        result = await c.call_tool(f"{name}_search_tickets", {"text": "printer"})
    assert result.data[0]["title"] == "Printer on fire"
    assert key_pem(key) not in stack.api("GET", "/api/sign-ins").text


async def test_a_key_the_token_service_does_not_know_is_refused(setup, samples):
    stack = setup.stack
    samples.control_tokens(
        jwt_client={"client_id": "gateway-x", "public_key": public_pem(ec_key())}
    )
    made = stack.api(
        "POST",
        "/api/sign-ins",
        json={
            "name": "unknown-key",
            "type": "service_token",
            "settings": {
                "token_url": f"{samples.tokens}/oauth/token",
                "client_id": "gateway-x",
                "send_credentials": "private_key_jwt",
                "signing_alg": "ES256",
            },
            "secrets": {"private_key": key_pem(ec_key())},
        },
    )
    assert made.status_code == 201, made.text
    test = stack.api("POST", "/api/sign-ins/unknown-key/test").json()
    assert not test["ok"] and "bad signature" in test["text"], test


# -- token_file ---------------------------------------------------------------------------------


async def test_a_token_file_is_read_again_when_the_platform_replaces_it(setup, samples):
    stack = setup.stack
    folder = setup.secrets / "docs-token"
    kubernetes_secret(folder, {"token": SAMPLE_DOCS_KEY + "\n"}, "v1")
    stack.add_server(
        {
            "name": "docs-file",
            "url": f"http://127.0.0.1:{samples.docs_port}/mcp",
            "allow_http": True,
            "sign_in": {
                "mode": "new",
                "name": "docs-file-token",
                "type": "token_file",
                "settings": {"path": "docs-token/token", "header": "X-Api-Key", "prefix": ""},
            },
        }
    )
    key = stack.add_app("file-app", [{"server": "docs-file", "tools": "all-approved"}])
    assert (await _search(stack, key, "docs-file_search_docs")).data == ["vpn"]

    kubernetes_secret(folder, {"token": "a-token-the-server-refuses"}, "v2")
    for copy in (0, 1):
        with pytest.raises(ToolError):
            await _search(stack, key, "docs-file_search_docs", copy)
    kubernetes_secret(folder, {"token": SAMPLE_DOCS_KEY}, "v3")
    for copy in (0, 1):
        assert (await _search(stack, key, "docs-file_search_docs", copy)).data == ["vpn"]


async def test_a_token_file_outside_the_folder_is_refused_on_save(setup, tmp_path):
    (tmp_path / "token").write_text("x")
    (setup.secrets / "escape").symlink_to(tmp_path / "token")
    for path, message in (
        ("../token", "must not contain '..'"),
        (str(tmp_path / "token"), "is outside the secrets folder"),
        ("escape", "leads outside the secrets folder"),
        ("missing/token", "doesn't exist in the secrets folder"),
    ):
        answer = setup.stack.api(
            "POST",
            "/api/sign-ins",
            json={"name": "escape", "type": "token_file", "settings": {"path": path}},
        )
        assert answer.status_code == 400 and message in answer.json()["detail"], answer.text


# -- the company proxy --------------------------------------------------------------------------


async def test_public_hosts_go_through_the_proxy_and_internal_ones_never(setup, samples):
    stack = setup.stack
    internal = docs_body(samples, name="docs-internal")  # 127.0.0.1, marked internal
    stack.add_server(internal)
    body = _docs_body(
        setup,
        "docs-public",
        f"https://{PUBLIC_NAME}:{setup.mtls_port}/mcp",
        client_cert_file="docs/tls.crt",
        client_key_file="docs/tls.key",
    )
    body["host_kind"] = "public"
    stack.add_server(body)  # tools listed through the proxy, with the client certificate
    key = stack.add_app(
        "public-app",
        [
            {"server": "docs-public", "tools": "all-approved"},
            {"server": "docs-internal", "tools": "all-approved"},
        ],
    )
    for copy in (0, 1):
        assert (await _search(stack, key, "docs-public_search_docs", copy)).data == ["vpn"]
        assert (await _search(stack, key, "docs-internal_search_docs", copy)).data == ["vpn"]

    targets = set(setup.proxy.targets)
    assert f"CONNECT {PUBLIC_NAME}:{setup.mtls_port}" in targets
    # docs-internal, and every other server and token service in this module, is
    # internal (127.0.0.1): none of them may have reached the proxy.
    assert targets == {f"CONNECT {PUBLIC_NAME}:{setup.mtls_port}"}, targets
