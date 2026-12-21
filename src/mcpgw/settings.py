"""How the program runs: every environment variable, checked once at start.

Why this exists: the ADR (section 18) keeps "how the program runs" in the
environment and "what it manages" in the database. A wrong setting must stop
the program at start with a message that names the setting, what was found and
what was expected, instead of failing later in the middle of a call.
"""

from __future__ import annotations

import re
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_DURATION = re.compile(r"^\s*(\d+)\s*(ms|s|m|h)?\s*$")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# Settings whose value is never printed in an error: addresses can carry a
# password (postgresql://user:password@host), and secrets are secrets.
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,30}")
_HIDDEN = re.compile(r"(url|proxy|endpoint|secret|token|password|key)s?$", re.IGNORECASE)


def _scheme(url: str) -> str:
    """Only the scheme of ``url``, safe to print, or "no scheme"."""
    scheme = url.partition("://")[0] if "://" in url else ""
    return f"{scheme}://…" if _SCHEME.fullmatch(scheme) else "no scheme"


#: libpq's TLS options in a database address, as asyncpg reads them from a
#: connection string. SQLAlchemy passes an address's options on to asyncpg as
#: keyword arguments, and asyncpg has none by these names, so
#: ``split_tls_options`` takes them out for SQLAlchemy (issue #65).
TLS_OPTIONS = (
    "sslmode",
    "sslrootcert",
    "sslcert",
    "sslkey",
    "sslpassword",
    "sslcrl",
    "sslnegotiation",
    "ssl_min_protocol_version",
    "ssl_max_protocol_version",
)
#: ``?ssl=require``, as SQLAlchemy's asyncpg documentation writes it, means ``sslmode``.
_SSL_MODES = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}


def split_tls_options(url: str) -> tuple[str, str | None]:
    """The database address without its TLS options, and those options on their own.

    The options come back as an asyncpg connection string without a host
    (``postgresql://?sslmode=verify-full&sslrootcert=...``). Given to
    ``asyncpg.connect`` as ``dsn`` next to the host, user and database that
    SQLAlchemy passes, asyncpg applies them exactly as for a full address,
    libpq's rules included (``require`` with a root certificate checks it).
    ``None`` when the address has none. ``?ssl=<mode>`` counts as ``sslmode``.
    """
    parts = urlsplit(url)
    kept: list[tuple[str, str]] = []
    tls: list[tuple[str, str]] = []
    for name, value in parse_qsl(parts.query, keep_blank_values=True):
        if name == "ssl" and value in _SSL_MODES:
            name = "sslmode"
        (tls if name in TLS_OPTIONS else kept).append((name, value))
    rest = urlunsplit(parts._replace(query=urlencode(kept)))
    return rest, ("postgresql://?" + urlencode(tls)) if tls else None


def parse_duration(value: str | int | float | timedelta) -> timedelta:
    """Turn ``"30s"``, ``"5m"``, ``"1h"`` or a number of seconds into a timedelta."""
    if isinstance(value, timedelta):
        return value
    if isinstance(value, int | float):
        return timedelta(seconds=value)
    match = _DURATION.match(value)
    if not match:
        raise ValueError(f"expected a duration such as 30s, 5m or 1h, found {value!r}")
    number, unit = int(match.group(1)), match.group(2) or "s"
    seconds = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit] * number
    return timedelta(seconds=seconds)


class Settings(BaseSettings):
    """All runtime settings. Field names map to ``MCPGW_<NAME>`` variables."""

    model_config = SettingsConfigDict(env_prefix="MCPGW_", extra="ignore")

    database_url: str = Field(
        description="Postgres address, such as postgresql://user:pass@host/db. Needs a direct "
        "connection (no transaction pooler), because each copy keeps a LISTEN connection open. "
        "TLS options in the address, such as ?sslmode=verify-full&sslrootcert=/path/ca.crt, "
        "apply to every connection. Required, unless MCPGW_DATABASE_URL_FILE is set",
        examples=["postgresql://mcpgw:PASSWORD@db.example.com:5432/mcpgw"],
    )
    database_url_file: Path | None = Field(
        default=None,
        description="A file holding the Postgres address instead, such as a mounted Secret, so "
        "the password isn't in the environment. Set this or MCPGW_DATABASE_URL, not both",
        examples=["/var/lib/mcpgw/db/url"],
    )
    encryption_keys_file: Path = Field(
        description="File with one Fernet key per line, newest first: the first key encrypts, "
        "every key decrypts. `mcpgw keygen` makes one. Required",
        examples=["/var/lib/mcpgw/keys/encryption.key"],
    )
    public_url: str = Field(
        default="http://localhost:8080",
        description="The address apps use. Must be HTTPS unless the host is localhost",
        examples=["https://mcp.example.com"],
    )
    ui_url: str | None = Field(
        default=None,
        description="Where people open the console, if not the public URL. The admin API only "
        "accepts requests from this origin, and links in notifications point here",
        examples=["https://mcp-console.example.com"],
    )
    audience: str | None = Field(
        default=None,
        description="The gateway's own identifier, and the default for MCPGW_OIDC_AUDIENCE",
        examples=["https://mcp.example.com/mcp"],
    )
    role: Literal["gateway", "control", "all"] = Field(
        default="all",
        description="What this copy runs: gateway (serves /mcp to apps), control (the console, "
        "admin API, health checks and notifications) or all (both, for one machine)",
        examples=["gateway"],
    )
    max_stale: timedelta = Field(
        default=timedelta(minutes=5),
        description="How long a copy keeps serving from its snapshot without reaching Postgres, "
        "at least 30s. After that it refuses calls with a clear message",
        examples=["10m"],
    )
    log_days: int = Field(
        default=7,
        ge=1,
        le=366,
        description="How many days the call log keeps calls for the Activity page",
        examples=[14],
    )
    log_people: Literal["id", "hash", "none"] = Field(
        default="hash",
        description="How the call log names the person behind a company token, and the admin "
        "behind a Try it run: hash (a keyed hash: the same person gets the same label on every "
        "copy, but it can't be turned back into a name), id (their sub; for a Try it run, the "
        "admin's login name) or none",
        examples=["none"],
    )
    host: str = Field(
        default="0.0.0.0",  # noqa: S104 - inside a container; compose publishes on 127.0.0.1
        description="Address the program listens on, inside the container",
        examples=["0.0.0.0"],  # noqa: S104 - an example
    )
    port: int = Field(default=8080, description="Port the program listens on, inside the container")
    local_setup: bool = Field(
        default=False,
        description="Laptop mode: allows this computer's own address (host.containers.internal), "
        "and on_change: accept in files. Never for production",
        examples=[True],
    )
    allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Extra Host header values accepted on /mcp and the console, comma separated",
        examples=["gateway:8080,mcp.internal.example.com"],
    )
    copy_id: str | None = Field(
        default=None,
        description="Name of this copy on Overview and Settings; default the host name",
        examples=["gateway-1"],
    )
    max_result_bytes: int = Field(
        default=1024 * 1024,
        ge=1024,
        description="Largest tool result the gateway passes on, in bytes (ADR section 6). "
        "Larger results, and compressed ones, are refused with a clear message",
        examples=[262144],
    )
    try_it_runs_per_minute: int = Field(
        default=10,
        ge=0,
        le=600,
        description="Tools each admin may run from Try it per minute, per control copy. "
        "0 switches running tools from Try it off; explaining still works",
        examples=[0],
    )
    reload_interval: timedelta = Field(
        default=timedelta(seconds=10),
        description="How often a copy reloads its snapshot without a change notice, in case a "
        "notice was lost",
    )
    health_interval: timedelta = Field(
        default=timedelta(seconds=30), description="How often control checks each server"
    )
    tools_interval: timedelta = Field(
        default=timedelta(minutes=5),
        description="How often control lists each server's tools again",
    )
    drain: timedelta = Field(
        default=timedelta(seconds=10),
        description="On SIGTERM: how long to report not ready while still taking calls, at most "
        "5m. Then running calls get 35 s, so the platform must allow drain + 35 s and a margin",
        examples=["20s"],
    )
    notify_retry: timedelta = Field(
        default=timedelta(seconds=30),
        description="Wait before retrying a failed notification; doubles each time, up to 1h",
        examples=["1m"],
    )
    notify_attempts: int = Field(
        default=6,
        ge=1,
        le=20,
        description="Attempts per notification before it is marked failed. A 4xx answer "
        "(except 408 and 429) fails at once",
        examples=[10],
    )
    notify_repeat: timedelta = Field(
        default=timedelta(minutes=30),
        description="The same alert goes to a channel at most once per this long",
        examples=["2h"],
    )
    ui_dir: Path | None = Field(
        default=None, description="Folder with a built console to serve instead of the bundled one"
    )
    metrics_token: SecretStr | None = Field(
        default=None,
        description="Bearer token Prometheus must send for /metrics, at least 16 characters. "
        "Unset, /metrics is off (404)",
    )
    metrics_token_file: Path | None = Field(
        default=None,
        description="File holding MCPGW_METRICS_TOKEN (a mounted secret). Set one of the two",
        examples=["/var/lib/mcpgw/metrics/token"],
    )
    trace_link: str | None = Field(
        default=None,
        description="Address of a trace in your tracing tool, with {trace_id} in it (ADR 16). "
        "Activity then links each call's trace ID there",
        examples=["https://grafana.example.com/explore?traceId={trace_id}"],
    )
    samples: list[dict] = Field(
        default_factory=list,
        description="Local setup only: sample servers the add-server form offers, as JSON",
    )
    proxy: str | None = Field(
        default=None,
        description="Company HTTP(S) proxy for hosts marked public; internal hosts never use it. "
        "The proxy itself must block cloud metadata and internal ranges: it resolves the names",
        examples=["http://proxy.example.com:3128"],
    )
    oidc_issuer: str | None = Field(
        default=None,
        description="Company login (OIDC issuer). Set, /mcp also accepts its tokens (ADR 10). "
        "Must be HTTPS unless the host is localhost",
        examples=["https://sso.example.com/realms/acme"],
    )
    oidc_audience: str | None = Field(
        default=None,
        description="What company tokens must be issued for (aud), default MCPGW_AUDIENCE. "
        "For Entra ID, the gateway API's client ID",
        examples=["https://mcp.example.com/mcp"],
    )
    oidc_preset: Literal["keycloak", "entra", "okta", "auth0", "generic"] | None = Field(
        default=None,
        description="Required with MCPGW_OIDC_ISSUER: where the login puts the client ID, "
        "and how it marks a person (mcpgw.oidc). There is no default, because a wrong guess "
        "could read an app's token as a person's",
        examples=["keycloak"],
    )
    oidc_person_claim: str | None = Field(
        default=None,
        description="generic only: the claim that marks a person, as claim or claim=value. "
        "Without it no generic token is a person, so rules with groups match nobody",
        examples=["idtyp=user"],
    )
    oidc_client_id_claims: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Claims holding the client ID, comma separated, first found wins; default "
        "from the preset. A token without one is refused: the gateway never falls back to sub",
        examples=["azp,client_id"],
    )
    oidc_groups_claim: str = Field(
        default="groups",
        description="Claim holding a person's groups. A namespaced name works too",
        examples=["https://example.com/groups"],
    )
    ui_oidc_client_id: str | None = Field(
        default=None,
        description="Company login for the console: the client ID of the console's OIDC client. "
        "Needs MCPGW_OIDC_ISSUER, MCPGW_OIDC_PRESET and MCPGW_ADMIN_GROUPS (ADR section 10)",
        examples=["mcp-gateway-console"],
    )
    ui_oidc_client_secret: SecretStr | None = Field(
        default=None, description="The console client's secret, when the client is confidential"
    )
    ui_oidc_client_secret_file: Path | None = Field(
        default=None,
        description="File holding MCPGW_UI_OIDC_CLIENT_SECRET (a mounted secret). Set one of "
        "the two",
        examples=["/run/secrets/mcpgw/console-client-secret"],
    )
    ui_oidc_name: str = Field(
        default="company login",
        max_length=60,
        description='The name on the login button: "Sign in with <name>"',
        examples=["Acme"],
    )
    ui_oidc_scopes: str = Field(
        default="openid profile email",
        description="Scopes the console asks for, space separated, including openid; add groups "
        "if your login needs it (Okta)",
        examples=["openid profile email groups"],
    )
    admin_groups: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Groups whose people are console admins, comma separated, as the login "
        "sends them. Required with MCPGW_UI_OIDC_CLIENT_ID",
        examples=["/console-admins"],
    )
    viewer_groups: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Groups whose people may see the console but change nothing. Everyone in "
        "neither group gets no access",
        examples=["/console-viewers"],
    )
    secrets_dir: Path = Field(
        default=Path("/run/secrets/mcpgw"),
        description="The only folder token files, certificate files and ${file:…} references "
        "may come from. Paths must stay inside it, also after following links",
        examples=["/run/secrets/mcpgw"],
    )
    secret_refresh: timedelta = Field(
        default=timedelta(minutes=1),
        description="How often control reads the ${env:…} and ${file:…} secrets of files again",
        examples=["5m"],
    )

    @model_validator(mode="before")
    @classmethod
    def _url_from_file(cls, data: object) -> object:
        """Read ``MCPGW_DATABASE_URL_FILE``, so the password needn't be in the environment."""
        if not isinstance(data, dict) or not data.get("database_url_file"):
            return data
        if data.get("database_url"):
            raise ValueError("set MCPGW_DATABASE_URL or MCPGW_DATABASE_URL_FILE, not both")
        path = Path(data["database_url_file"])
        try:
            url = path.read_text(encoding="utf-8").strip()
        except OSError as error:
            reason = error.strerror
            raise ValueError(f"MCPGW_DATABASE_URL_FILE: can't read {path}: {reason}") from None
        return {**data, "database_url": url}

    @field_validator(
        "max_stale",
        "reload_interval",
        "health_interval",
        "tools_interval",
        "drain",
        "notify_retry",
        "notify_repeat",
        "secret_refresh",
        mode="before",
    )
    @classmethod
    def _duration(cls, value: object) -> timedelta:
        return parse_duration(value)  # type: ignore[arg-type]

    @field_validator(
        "allowed_hosts", "oidc_client_id_claims", "admin_groups", "viewer_groups", mode="before"
    )
    @classmethod
    def _split_hosts(cls, value: object) -> object:
        if isinstance(value, str):
            return [h.strip() for h in value.split(",") if h.strip()]
        return value

    @field_validator(
        "metrics_token",
        "metrics_token_file",
        "oidc_issuer",
        "oidc_audience",
        "oidc_preset",
        "oidc_person_claim",
        "ui_oidc_client_id",
        "ui_oidc_client_secret",
        "ui_oidc_client_secret_file",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("trace_link")
    @classmethod
    def _trace_link(cls, value: str | None) -> str | None:
        if not value or not value.strip():
            return None  # compose passes an empty value when it isn't set
        value = value.strip()
        if "{trace_id}" not in value:
            raise ValueError("expected an address with {trace_id} in it (value hidden)")
        if urlsplit(value).scheme not in ("http", "https"):
            raise ValueError("expected an http(s) address (value hidden)")
        return value

    def trace_url(self, trace_id: str | None) -> str | None:
        """The link to a trace in the company's tool, or ``None`` without ``MCPGW_TRACE_LINK``."""
        if not self.trace_link or not trace_id:
            return None
        return self.trace_link.replace("{trace_id}", trace_id)

    @field_validator("proxy")
    @classmethod
    def _proxy(cls, value: str | None) -> str | None:
        """An http(s) address with nothing but a host and port (ADR section 18).

        Why so strict: the proxy sees every request to public hosts, so a typo
        must stop the program, not send traffic somewhere else. The message
        never repeats the value, because a proxy address may carry a password.
        """
        if not value or not value.strip():
            return None
        parts = urlsplit(value.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("expected an address such as http://proxy.example.com:3128")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("expected only a scheme, host and port, without a path")
        try:
            parts.port  # noqa: B018 - raises on a port that isn't a number
        except ValueError:
            raise ValueError("the port is not a number") from None
        return value.strip().rstrip("/")

    @field_validator("database_url")
    @classmethod
    def _asyncpg_url(cls, value: str) -> str:
        if not value.startswith(("postgresql://", "postgresql+asyncpg://", "postgres://")):
            raise ValueError(
                f"expected a postgresql:// address, found {_scheme(value)} (value hidden)"
            )
        return value

    @model_validator(mode="after")
    def _check(self) -> Settings:
        if self.max_stale < timedelta(seconds=30):
            raise ValueError(f"MCPGW_MAX_STALE must be at least 30s, found {self.max_stale}")
        if self.drain > timedelta(minutes=5):
            raise ValueError(f"MCPGW_DRAIN must be at most 5m, found {self.drain}")
        self._check_metrics_token()
        self.public_url = self.public_url.rstrip("/")
        self.ui_url = (self.ui_url or self.public_url).rstrip("/")
        self.audience = self.audience or f"{self.public_url}/mcp"
        self.oidc_audience = self.oidc_audience or self.audience
        if self.oidc_issuer:
            from mcpgw.oidc import check_issuer

            try:
                check_issuer(self.oidc_issuer)
            except ValueError as error:
                raise ValueError(f"MCPGW_OIDC_ISSUER: {error}") from None
            if self.oidc_preset is None:
                # No default: a wrong guess could read an app's token as a person's.
                raise ValueError(
                    "MCPGW_OIDC_PRESET must be set with MCPGW_OIDC_ISSUER: "
                    "keycloak, entra, okta, auth0 or generic"
                )
        if self.oidc_person_claim:
            if self.oidc_preset != "generic":
                raise ValueError(
                    "MCPGW_OIDC_PERSON_CLAIM is only for MCPGW_OIDC_PRESET=generic; "
                    "the other presets have their own person test"
                )
            from mcpgw.oidc import person_claim_test

            try:
                person_claim_test(self.oidc_person_claim)
            except ValueError as error:
                raise ValueError(f"MCPGW_OIDC_PERSON_CLAIM: {error}") from None
        self._check_console_login()
        for name, url in (("MCPGW_PUBLIC_URL", self.public_url), ("MCPGW_UI_URL", self.ui_url)):
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError(
                    f"{name} must be an http(s) address, found {_scheme(url)} (value hidden)"
                )
            if parts.scheme == "http" and parts.hostname not in _LOCAL_HOSTS:
                raise ValueError(
                    f"{name} uses plain HTTP for {parts.hostname!r}. App keys and passwords "
                    "must not travel unprotected: put an HTTPS proxy in front and use https://"
                )
        return self

    def _check_console_login(self) -> None:
        """Company login for the console: all of its settings, or none (ADR section 10).

        ``MCPGW_ADMIN_GROUPS`` has no default: without it nobody could change
        anything, or, worse, a guess would make everyone an admin.
        """
        if self.ui_oidc_client_secret_file is not None:
            if self.ui_oidc_client_secret is not None:
                raise ValueError(
                    "set MCPGW_UI_OIDC_CLIENT_SECRET or MCPGW_UI_OIDC_CLIENT_SECRET_FILE, not both"
                )
            try:
                text = self.ui_oidc_client_secret_file.read_text().strip()
            except OSError as error:
                raise ValueError(
                    f"MCPGW_UI_OIDC_CLIENT_SECRET_FILE can't be read: {error.strerror}"
                ) from None
            if not text:
                raise ValueError(
                    f"MCPGW_UI_OIDC_CLIENT_SECRET_FILE {self.ui_oidc_client_secret_file} is empty"
                )
            self.ui_oidc_client_secret = SecretStr(text)
        if not self.ui_oidc_client_id:
            for name, value in (
                ("MCPGW_ADMIN_GROUPS", self.admin_groups),
                ("MCPGW_VIEWER_GROUPS", self.viewer_groups),
                ("MCPGW_UI_OIDC_CLIENT_SECRET", self.ui_oidc_client_secret),
            ):
                if value:
                    raise ValueError(
                        f"{name} is set but MCPGW_UI_OIDC_CLIENT_ID isn't: set the console's "
                        "client ID to turn company login for the console on"
                    )
            return
        if not self.oidc_issuer:
            raise ValueError(
                "MCPGW_UI_OIDC_CLIENT_ID needs MCPGW_OIDC_ISSUER (and MCPGW_OIDC_PRESET): "
                "the company login the console signs in with"
            )
        if not self.admin_groups:
            raise ValueError(
                "MCPGW_ADMIN_GROUPS must be set when company login for the console is on "
                "(MCPGW_UI_OIDC_CLIENT_ID): the groups whose people are admins, comma "
                "separated, as the login sends them (Keycloak with full group paths: /admins)"
            )
        if "openid" not in self.ui_oidc_scopes.split():
            raise ValueError("MCPGW_UI_OIDC_SCOPES must include openid")

    @property
    def console_login(self) -> bool:
        """Whether people can sign in to the console with the company login."""
        return bool(self.ui_oidc_client_id)

    def _check_metrics_token(self) -> None:
        """Read ``MCPGW_METRICS_TOKEN_FILE`` once, and refuse a token that is easy to guess."""
        if self.metrics_token_file is not None:
            if self.metrics_token is not None:
                raise ValueError("set MCPGW_METRICS_TOKEN or MCPGW_METRICS_TOKEN_FILE, not both")
            try:
                text = self.metrics_token_file.read_text().strip()
            except OSError as error:
                raise ValueError(
                    f"MCPGW_METRICS_TOKEN_FILE can't be read: {error.strerror}"
                ) from None
            if not text:
                raise ValueError(f"MCPGW_METRICS_TOKEN_FILE {self.metrics_token_file} is empty")
            self.metrics_token = SecretStr(text)
        if self.metrics_token is not None and len(self.metrics_token.get_secret_value()) < 16:
            raise ValueError("MCPGW_METRICS_TOKEN must be at least 16 characters")

    def _postgresql_url(self, scheme: str) -> str:
        url = self.database_url
        for prefix in ("postgresql+asyncpg://", "postgresql://", "postgres://"):
            if url.startswith(prefix):
                return scheme + url[len(prefix) :]
        return url

    @property
    def sqlalchemy_url(self) -> str:
        """The database address in the form SQLAlchemy's asyncpg driver expects.

        Without TLS options: those go to asyncpg as ``database_tls_dsn``.
        """
        return split_tls_options(self._postgresql_url("postgresql+asyncpg://"))[0]

    @property
    def database_tls_dsn(self) -> str | None:
        """The address's TLS options for the SQLAlchemy pools (``split_tls_options``)."""
        return split_tls_options(self._postgresql_url("postgresql://"))[1]

    @property
    def asyncpg_url(self) -> str:
        """The database address for a raw asyncpg connection (used by LISTEN).

        With its TLS options: asyncpg reads them from the address itself.
        ``?ssl=<mode>`` is written as ``sslmode``, which is what asyncpg reads.
        """
        rest, tls = split_tls_options(self._postgresql_url("postgresql://"))
        if tls is None:
            return rest
        return rest + ("&" if urlsplit(rest).query else "?") + tls.removeprefix("postgresql://?")

    @property
    def runs_gateway(self) -> bool:
        """Whether this process serves ``/mcp``."""
        return self.role in ("gateway", "all")

    @property
    def runs_control(self) -> bool:
        """Whether this process serves the UI, admin API and health checks."""
        return self.role in ("control", "all")

    def host_names(self) -> list[str]:
        """Host header values we accept: our own URLs, extras, and local names."""
        hosts = {urlsplit(self.public_url).netloc, urlsplit(self.ui_url or "").netloc}
        hosts.update(self.allowed_hosts)
        for url in (self.public_url, self.ui_url or ""):
            parts = urlsplit(url)
            if parts.hostname in _LOCAL_HOSTS:
                port = f":{parts.port}" if parts.port else ""
                hosts.update({f"localhost{port}", f"127.0.0.1{port}", f"[::1]{port}"})
        return sorted(h for h in hosts if h)


class SettingsError(SystemExit):
    """Raised at start when the environment is wrong. Prints a readable message."""


def explain(error: ValidationError) -> str:
    """Turn pydantic's error list into one line per broken setting."""
    lines = ["The gateway can't start because a setting is wrong:"]
    for item in error.errors():
        name = "MCPGW_" + "_".join(str(p) for p in item["loc"]).upper() if item["loc"] else ""
        found = item.get("input")
        # Never echo an address or a secret, not even redacted: a password
        # may hold any character, so no pattern finds it reliably. This
        # covers MCPGW_PROXY (its address may carry a password),
        # MCPGW_UI_OIDC_CLIENT_SECRET and MCPGW_METRICS_TOKEN too.
        hide = (
            found is None
            or isinstance(found, dict)
            or _HIDDEN.search(name)
            or "://" in str(found)
            or "@" in str(found)
        )
        found_text = "" if hide else f" (found {found!r})"
        lines.append(f"  {name}: {item['msg']}{found_text}".replace("Value error, ", ""))
    return "\n".join(lines)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once per process. Exits with a clear message if they are wrong."""
    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as error:
        raise SettingsError(explain(error)) from None
