"""A throwaway Keycloak with a test realm, for real company tokens (ADR section 24).

Started like the test Postgres (``tests.helpers.Postgres``): one container
with a random name on a free local port, removed with its volumes in
``close()``, which the fixture calls even when a test fails. The realms are
copied in before the container starts, so nothing on the host is mounted.

Every secret and password is made fresh for each run and lives only in the
container and this process. The realm ``acme``:

* ``support-assistant``: a confidential client with a service account (client
  credentials) and the password grant, so one client gives both an app token
  and a person token. Its service account is in ``support-leads`` on
  purpose: a client-credentials token must never match a groups rule, even
  when its account is in the group.
* ``unknown-bot``: valid tokens, but no app has this client ID.
* ``wrong-audience``: tokens without the gateway's audience.
* ``short-lived``: tokens that expire after 2 seconds.
* people: ``ada`` in ``support-leads``, ``bob`` in ``staff``.

The realm ``other`` has its own ``support-assistant`` with the same secret and
audience, so only the issuer (and its keys) tell its tokens apart.
"""

from __future__ import annotations

import json
import secrets
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import httpx2

from tests.helpers import PODMAN, free_port

IMAGE = "quay.io/keycloak/keycloak:26.8.3"
#: What company tokens are issued for in the tests (``MCPGW_OIDC_AUDIENCE``).
AUDIENCE = "https://gateway.test/mcp"


def _mappers(*, audience: bool = True, groups: bool = True) -> list[dict]:
    out = []
    if audience:
        out.append(
            {
                "name": "gateway audience",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "config": {
                    "included.custom.audience": AUDIENCE,
                    "access.token.claim": "true",
                    "id.token.claim": "false",
                },
            }
        )
    if groups:
        out.append(
            {
                "name": "groups",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-group-membership-mapper",
                "config": {
                    "claim.name": "groups",
                    "full.path": "true",
                    "access.token.claim": "true",
                    "id.token.claim": "false",
                    "userinfo.token.claim": "false",
                },
            }
        )
    return out


def _client(client_id: str, secret: str, *, lifespan: int | None = None, **mappers) -> dict:
    client = {
        "clientId": client_id,
        "enabled": True,
        "publicClient": False,
        "clientAuthenticatorType": "client-secret",
        "secret": secret,
        "serviceAccountsEnabled": True,
        "directAccessGrantsEnabled": True,
        "standardFlowEnabled": False,
        "protocol": "openid-connect",
        "protocolMappers": _mappers(**mappers),
        "attributes": {},
    }
    if lifespan is not None:
        client["attributes"]["access.token.lifespan"] = str(lifespan)
    return client


def _person(username: str, password: str, groups: list[str]) -> dict:
    return {
        "username": username,
        "enabled": True,
        "email": f"{username}@example.com",
        "emailVerified": True,
        "firstName": username.title(),
        "lastName": "Test",
        "credentials": [{"type": "password", "value": password, "temporary": False}],
        "groups": groups,
        "requiredActions": [],
    }


def realms(secret: str, password: str) -> list[dict]:
    """The two test realms."""
    acme = {
        "realm": "acme",
        "enabled": True,
        "accessTokenLifespan": 300,
        "groups": [{"name": "support-leads"}, {"name": "staff"}],
        "clients": [
            _client("support-assistant", secret),
            _client("unknown-bot", secret),
            _client("wrong-audience", secret, audience=False),
            _client("short-lived", secret, lifespan=2),
        ],
        "users": [
            _person("ada", password, ["/support-leads"]),
            _person("bob", password, ["/staff"]),
            {
                "username": "service-account-support-assistant",
                "enabled": True,
                "serviceAccountClientId": "support-assistant",
                "groups": ["/support-leads"],
            },
        ],
    }
    other = {
        "realm": "other",
        "enabled": True,
        "clients": [_client("support-assistant", secret)],
    }
    return [acme, other]


class Keycloak:
    """One Keycloak container with the test realms, on a free local port."""

    def __init__(self) -> None:
        self.secret = f"test-only-{secrets.token_urlsafe(18)}"
        self.password = f"test-only-{secrets.token_urlsafe(12)}"
        self.port = free_port()
        self.container = f"mcpgw-test-kc-{uuid.uuid4().hex[:8]}"
        self.url = f"http://127.0.0.1:{self.port}"
        try:
            self._start()
        except BaseException:
            self.close()
            raise

    def _start(self) -> None:
        subprocess.run(
            [
                PODMAN,
                "create",
                "--name",
                self.container,
                "-p",
                f"127.0.0.1:{self.port}:8080",
                IMAGE,
                "start-dev",
                "--import-realm",
                "--http-port=8080",
            ],
            check=True,
            capture_output=True,
        )
        with tempfile.TemporaryDirectory() as folder:
            Path(folder).chmod(0o755)  # Keycloak runs as another user inside
            for realm in realms(self.secret, self.password):
                path = Path(folder) / f"{realm['realm']}-realm.json"
                path.write_text(json.dumps(realm))
                path.chmod(0o644)
            subprocess.run(
                [PODMAN, "cp", folder, f"{self.container}:/opt/keycloak/data/import"],
                check=True,
                capture_output=True,
            )
        subprocess.run([PODMAN, "start", self.container], check=True, capture_output=True)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            try:
                if all(
                    httpx2.get(f"{self.issuer(r)}/.well-known/openid-configuration").status_code
                    == 200
                    for r in ("acme", "other")
                ):
                    return
            except httpx2.HTTPError:
                pass
            time.sleep(1)
        logs = subprocess.run([PODMAN, "logs", "--tail", "40", self.container], capture_output=True)
        raise TimeoutError(f"Keycloak did not start:\n{logs.stdout.decode(errors='replace')}")

    def issuer(self, realm: str = "acme") -> str:
        """The issuer of a realm, as the gateway and the tokens name it."""
        return f"{self.url}/realms/{realm}"

    def _token(self, realm: str, **form) -> str:
        r = httpx2.post(f"{self.issuer(realm)}/protocol/openid-connect/token", data=form)
        r.raise_for_status()
        return r.json()["access_token"]

    def app_token(self, client_id: str = "support-assistant", realm: str = "acme") -> str:
        """A client-credentials token: an app, no person."""
        return self._token(
            realm, grant_type="client_credentials", client_id=client_id, client_secret=self.secret
        )

    def person_token(self, username: str, client_id: str = "support-assistant") -> str:
        """A token for a person, from the password grant (test realm only)."""
        return self._token(
            "acme",
            grant_type="password",
            client_id=client_id,
            client_secret=self.secret,
            username=username,
            password=self.password,
        )

    def close(self) -> None:
        """Remove the container and its volumes."""
        subprocess.run([PODMAN, "rm", "-f", "-v", self.container], capture_output=True)
