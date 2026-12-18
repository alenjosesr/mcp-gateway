"""The settings of each sign-in type (ADR section 8).

Why this exists: token services do the same job with different field names, so
the differences are settings, not code. Each type is one Pydantic model. The
model checks the settings when they are saved, and its JSON schema produces the
form in the UI. Secret values (passwords, client secrets, secret header values)
never live in these models; they are stored encrypted next to them.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

#: Headers that belong to the connection, the proxy or the MCP session, not to a sign-in.
_FORBIDDEN_HEADERS = {
    "host",
    "cookie",
    "connection",
    "keep-alive",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
    "expect",
    "authorization-info",
}
_FORBIDDEN_PREFIXES = ("content-", "mcp-", "proxy-")
#: RFC 9110 "token": the only characters a header name may have.
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def check_header_name(name: str) -> str:
    """Refuse header names that would let a setting break or hijack the HTTP request."""
    stripped = name.strip()
    lowered = stripped.lower()
    if not _HEADER_NAME.fullmatch(stripped):
        raise ValueError(f"{name!r} is not a valid header name")
    if lowered in _FORBIDDEN_HEADERS or lowered.startswith(_FORBIDDEN_PREFIXES):
        raise ValueError(
            f"the header {name!r} can't be set: Host, Cookie, Connection, Keep-Alive, "
            "Transfer-Encoding, TE, Trailer, Upgrade, Expect, Content-*, Proxy-* and Mcp-* "
            "belong to the HTTP connection itself"
        )
    return stripped


def no_control_characters(value: str | None) -> str | None:
    """Refuse line breaks and other control characters in text that goes into a header.

    Why: a line break would end the header and start another one. The HTTP
    library refuses them when sending, but the admin should hear it on save.
    """
    if value is not None and _CONTROL.search(value):
        raise ValueError("must not contain line breaks or other control characters")
    return value


class ExtraHeader(BaseModel):
    """A header sent with every request, for servers that want an API key *and* a token."""

    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, Field(min_length=1, max_length=100)]
    secret: bool = Field(default=False, description="Store the value encrypted and hide it")
    value: str | None = Field(default=None, description="Only for non-secret headers")

    _name = field_validator("name")(classmethod(lambda cls, v: check_header_name(v)))
    _value = field_validator("value")(classmethod(lambda cls, v: no_control_characters(v)))


class Common(BaseModel):
    """Settings that work with every type."""

    model_config = ConfigDict(extra="forbid")
    extra_headers: list[ExtraHeader] = Field(default_factory=list)
    ca_pem: str | None = Field(
        default=None, description="Company certificate authority, PEM text, for internal HTTPS"
    )


class NoneSettings(Common):
    """No sign-in. For servers on a private network; the UI shows a warning."""

    type: Literal["none"] = "none"


class FixedSettings(Common):
    """A fixed header, such as an API key or a long-lived token. Secret: ``value``."""

    type: Literal["fixed"] = "fixed"
    header: str = "Authorization"
    prefix: str = Field(default="Bearer ", description="Text before the value, may be empty")

    _header = field_validator("header")(classmethod(lambda cls, v: check_header_name(v)))
    _prefix = field_validator("prefix")(classmethod(lambda cls, v: no_control_characters(v)))


class BasicSettings(Common):
    """HTTP Basic. Secret: ``password``."""

    type: Literal["basic"] = "basic"
    username: Annotated[str, Field(min_length=1, max_length=200)]


class ResponseFields(BaseModel):
    """Where the token and its lifetime are in the token service's answer (dotted paths)."""

    model_config = ConfigDict(extra="forbid")
    # A field name, not a secret.
    token: str = "access_token"  # noqa: S105
    expires_in: str | None = "expires_in"
    expires_in_ms: str | None = None
    expires_at: str | None = None


class CredentialNames(BaseModel):
    """Names of the fields or headers that carry the client ID and secret."""

    model_config = ConfigDict(extra="forbid")
    id: str = "client_id"
    # A field name, not a secret.
    secret: str = "client_secret"  # noqa: S105

    _names = field_validator("id", "secret")(classmethod(lambda cls, v: no_control_characters(v)))


class AttachTo(BaseModel):
    """How the fetched token is sent to the server."""

    model_config = ConfigDict(extra="forbid")
    header: str = "Authorization"
    prefix: str = "Bearer "

    _header = field_validator("header")(classmethod(lambda cls, v: check_header_name(v)))
    _prefix = field_validator("prefix")(classmethod(lambda cls, v: no_control_characters(v)))


class ServiceTokenSettings(Common):
    """Client ID + secret + token URL → a token that expires and is renewed.

    Secret: ``client_secret``.

    Covers standard OAuth client credentials and in-house token services, often
    called service access tokens (SAT), that use their own field names.
    """

    type: Literal["service_token"] = "service_token"
    token_url: HttpUrl
    client_id: Annotated[str, Field(min_length=1, max_length=500)]
    send_credentials: Literal["basic", "form", "json", "headers", "query"] = "basic"
    credential_names: CredentialNames = Field(default_factory=CredentialNames)
    method: Literal["POST", "GET"] = "POST"
    grant_type: str | None = Field(
        default="client_credentials", description="Empty for services without OAuth grant types"
    )
    extra_fields: dict[str, str] = Field(
        default_factory=dict, description="Sent with the request, such as scope"
    )
    send_resource: bool = Field(
        default=True, description="Send the MCP 'resource' field (RFC 8707)"
    )
    response: ResponseFields = Field(default_factory=ResponseFields)
    default_lifetime_s: int = Field(default=300, ge=10, le=86_400)
    attach: AttachTo = Field(default_factory=AttachTo)
    new_token_cancels_old: bool = Field(
        default=False, description="Each fetch cancels the previous token at the service"
    )

    @model_validator(mode="after")
    def _credential_headers(self) -> ServiceTokenSettings:
        """Sent as headers, the credential names must be header names we allow."""
        if self.send_credentials == "headers":
            check_header_name(self.credential_names.id)
            check_header_name(self.credential_names.secret)
        return self

    @property
    def warns(self) -> list[str]:
        """Settings that work but deserve a warning in the UI."""
        out = []
        if self.send_credentials == "query":
            out.append("The secret goes in the URL, and URLs end up in logs.")
        if self.token_url.scheme != "https":
            out.append("The token URL uses plain HTTP.")
        return out


SignInSettings = Annotated[
    NoneSettings | FixedSettings | BasicSettings | ServiceTokenSettings,
    Field(discriminator="type"),
]

#: Secret value names per type, besides secret extra headers.
SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "none": (),
    "fixed": ("value",),
    "basic": ("password",),
    "service_token": ("client_secret",),
}

TYPES = ("none", "fixed", "basic", "service_token")


class _Parser(BaseModel):
    settings: SignInSettings


AnySettings = NoneSettings | FixedSettings | BasicSettings | ServiceTokenSettings


def parse_settings(raw: dict) -> AnySettings:
    """Validate stored or submitted settings into the right model."""
    return _Parser(settings=raw).settings


def form_schemas() -> dict[str, dict]:
    """JSON schema per type, for the UI to build its forms from."""
    models = {
        "none": NoneSettings,
        "fixed": FixedSettings,
        "basic": BasicSettings,
        "service_token": ServiceTokenSettings,
    }
    return {
        name: {"settings": model.model_json_schema(), "secrets": list(SECRET_FIELDS[name])}
        for name, model in models.items()
    }
