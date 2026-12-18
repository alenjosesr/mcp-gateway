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
from urllib.parse import urlsplit

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_DURATION = re.compile(r"^\s*(\d+)\s*(ms|s|m|h)?\s*$")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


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

    database_url: str = Field(description="Postgres address, postgresql://user:pass@host/db")
    encryption_keys_file: Path = Field(description="File with one Fernet key per line")
    public_url: str = "http://localhost:8080"
    ui_url: str | None = None
    audience: str | None = None
    role: Literal["gateway", "control", "all"] = "all"
    max_stale: timedelta = timedelta(minutes=5)
    log_days: int = Field(default=7, ge=1, le=366)
    log_people: Literal["id", "hash", "none"] = "id"
    host: str = "0.0.0.0"  # noqa: S104 - inside a container; compose publishes on 127.0.0.1
    port: int = 8080
    local_setup: bool = Field(
        default=False,
        description="Laptop mode: allows this computer's own address (host.containers.internal)",
    )
    allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description="Extra Host header values accepted on /mcp and the UI, comma separated",
    )
    copy_id: str | None = Field(default=None, description="Name of this copy, default hostname")
    max_result_bytes: int = Field(
        default=1024 * 1024,
        ge=1024,
        description="Largest tool result the gateway passes on, in bytes (ADR section 6)",
    )
    reload_interval: timedelta = timedelta(seconds=10)
    health_interval: timedelta = timedelta(seconds=30)
    tools_interval: timedelta = timedelta(minutes=5)
    drain: timedelta = Field(
        default=timedelta(seconds=10),
        description="On SIGTERM: how long to report not ready while still taking calls",
    )
    ui_dir: Path | None = Field(default=None, description="Built UI files, default bundled")
    trace_link: str | None = Field(
        default=None,
        description="Address of a trace in your tracing tool, with {trace_id} in it (ADR 16)",
    )
    samples: list[dict] = Field(
        default_factory=list,
        description="Local setup only: sample servers the add-server form offers, as JSON",
    )

    @field_validator(
        "max_stale", "reload_interval", "health_interval", "tools_interval", "drain", mode="before"
    )
    @classmethod
    def _duration(cls, value: object) -> timedelta:
        return parse_duration(value)  # type: ignore[arg-type]

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _split_hosts(cls, value: object) -> object:
        if isinstance(value, str):
            return [h.strip() for h in value.split(",") if h.strip()]
        return value

    @field_validator("trace_link")
    @classmethod
    def _trace_link(cls, value: str | None) -> str | None:
        if not value or not value.strip():
            return None  # compose passes an empty value when it isn't set
        value = value.strip()
        if "{trace_id}" not in value:
            raise ValueError(f"expected an address with {{trace_id}} in it, found {value!r}")
        if urlsplit(value).scheme not in ("http", "https"):
            raise ValueError(f"expected an http(s) address, found {value!r}")
        return value

    def trace_url(self, trace_id: str | None) -> str | None:
        """The link to a trace in the company's tool, or ``None`` without ``MCPGW_TRACE_LINK``."""
        if not self.trace_link or not trace_id:
            return None
        return self.trace_link.replace("{trace_id}", trace_id)

    @field_validator("database_url")
    @classmethod
    def _asyncpg_url(cls, value: str) -> str:
        if not value.startswith(("postgresql://", "postgresql+asyncpg://", "postgres://")):
            raise ValueError(f"expected a postgresql:// address, found {value.split(':')[0]}://…")
        return value

    @model_validator(mode="after")
    def _check(self) -> Settings:
        if self.max_stale < timedelta(seconds=30):
            raise ValueError(f"MCPGW_MAX_STALE must be at least 30s, found {self.max_stale}")
        if self.drain > timedelta(minutes=5):
            raise ValueError(f"MCPGW_DRAIN must be at most 5m, found {self.drain}")
        self.public_url = self.public_url.rstrip("/")
        self.ui_url = (self.ui_url or self.public_url).rstrip("/")
        self.audience = self.audience or f"{self.public_url}/mcp"
        for name, url in (("MCPGW_PUBLIC_URL", self.public_url), ("MCPGW_UI_URL", self.ui_url)):
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError(f"{name} must be an http(s) address, found {url!r}")
            if parts.scheme == "http" and parts.hostname not in _LOCAL_HOSTS:
                raise ValueError(
                    f"{name} uses plain HTTP for {parts.hostname!r}. App keys and passwords "
                    "must not travel unprotected: put an HTTPS proxy in front and use https://"
                )
        return self

    @property
    def sqlalchemy_url(self) -> str:
        """The database address in the form SQLAlchemy's asyncpg driver expects."""
        url = self.database_url
        for prefix in ("postgresql+asyncpg://", "postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+asyncpg://" + url[len(prefix) :]
        return url

    @property
    def asyncpg_url(self) -> str:
        """The database address for a raw asyncpg connection (used by LISTEN)."""
        return self.sqlalchemy_url.replace("postgresql+asyncpg://", "postgresql://", 1)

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
        found_text = "" if found is None or isinstance(found, dict) else f" (found {found!r})"
        lines.append(f"  {name}: {item['msg']}{found_text}".replace("Value error, ", ""))
    return "\n".join(lines)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once per process. Exits with a clear message if they are wrong."""
    try:
        return Settings()  # type: ignore[call-arg]
    except ValidationError as error:
        raise SettingsError(explain(error)) from None
