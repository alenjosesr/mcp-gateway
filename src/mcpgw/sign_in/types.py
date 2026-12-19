"""The settings of each sign-in type (ADR section 8).

Why this exists: token services do the same job with different field names, so
the differences are settings, not code. Each type is one Pydantic model. The
model checks the settings when they are saved, and its JSON schema produces the
form in the UI. Secret values (passwords, client secrets, private keys, secret
header values) never live in these models; they are stored encrypted next to
them. File names (``token_file``, certificate files) do: they point into
``MCPGW_SECRETS_DIR``, and the files are read when used (``mcpgw.secret_files``).
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from mcpgw import secret_files
from mcpgw.tls import check_client_certificate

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


def _file_name(value: str | None) -> str | None:
    return secret_files.check_name(value) if value is not None else None


class Common(BaseModel):
    """Settings that work with every type.

    A client certificate (mTLS) is either pasted, with its key stored as the
    secret ``client_key``, or two files in the secrets folder that the
    platform keeps up to date.
    """

    model_config = ConfigDict(extra="forbid")
    extra_headers: list[ExtraHeader] = Field(default_factory=list)
    ca_pem: str | None = Field(
        default=None, description="Company certificate authority, PEM text, for internal HTTPS"
    )
    client_cert_pem: str | None = Field(
        default=None,
        description="For servers that check who connects (mTLS). Its key is asked for as a secret.",
    )
    client_cert_file: str | None = Field(
        default=None,
        description="Or a certificate file in the secrets folder (MCPGW_SECRETS_DIR), "
        "for example tickets/tls.crt",
    )
    client_key_file: str | None = Field(
        default=None, description="The key file next to it, for example tickets/tls.key"
    )

    _files = field_validator("client_cert_file", "client_key_file")(
        classmethod(lambda cls, v: _file_name(v))
    )

    @model_validator(mode="after")
    def _client_certificate(self) -> Common:
        """One way to give a client certificate, complete, and readable."""
        if self.client_cert_pem and (self.client_cert_file or self.client_key_file):
            raise ValueError("give a pasted client certificate or certificate files, not both")
        if bool(self.client_cert_file) != bool(self.client_key_file):
            raise ValueError("a client certificate file needs its key file, and the other way")
        for name in ("ca_pem", "client_cert_pem"):
            if "PRIVATE KEY" in (getattr(self, name) or ""):
                # Settings are stored as they are and shown back; a key belongs in a secret.
                raise ValueError(
                    "the certificate text contains a private key. Paste only the "
                    "certificate here; the key goes in the client key field, which is encrypted"
                )
        if self.client_cert_pem:
            check_client_certificate(self.client_cert_pem)
        return self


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


class TokenFileSettings(Common):
    """A token the platform keeps in a file and replaces regularly. No secret is stored.

    For example a Kubernetes projected service account token. The file is read
    again whenever it changes, and its contents are sent like a fixed token.
    """

    type: Literal["token_file"] = "token_file"
    path: str = Field(
        description="File in the secrets folder (MCPGW_SECRETS_DIR), for example tickets/token"
    )
    header: str = "Authorization"
    prefix: str = Field(default="Bearer ", description="Text before the token, may be empty")

    _path = field_validator("path")(classmethod(lambda cls, v: secret_files.check_name(v)))
    _header = field_validator("header")(classmethod(lambda cls, v: check_header_name(v)))
    _prefix = field_validator("prefix")(classmethod(lambda cls, v: no_control_characters(v)))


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

    Secret: ``client_secret``, or ``private_key`` with ``private_key_jwt``.

    Covers standard OAuth client credentials and in-house token services, often
    called service access tokens (SAT), that use their own field names. With
    ``private_key_jwt`` (RFC 7523) no shared secret travels: the gateway signs
    a short assertion with its private key, and the token service checks it
    with the public key.
    """

    type: Literal["service_token"] = "service_token"
    token_url: HttpUrl
    client_id: Annotated[str, Field(min_length=1, max_length=500)]
    send_credentials: Literal["basic", "form", "json", "headers", "query", "private_key_jwt"] = (
        "basic"
    )
    signing_alg: Literal["RS256", "ES256"] = Field(
        default="RS256", description="Only for a signed assertion: RS256 for RSA keys, ES256 for EC"
    )
    key_id: str | None = Field(
        default=None,
        max_length=200,
        description="Only for a signed assertion: the key ID (kid), if the token service wants one",
    )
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
        if self.send_credentials == "private_key_jwt" and self.method != "POST":
            # RFC 7523 sends the assertion in a form body; in a URL it ends up in logs.
            raise ValueError("a signed assertion is sent with POST only")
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


AnySettings = (
    NoneSettings | FixedSettings | BasicSettings | ServiceTokenSettings | TokenFileSettings
)
SignInSettings = Annotated[AnySettings, Field(discriminator="type")]

#: Secret value names per type, besides secret extra headers. Some settings
#: change them: see ``secret_fields``.
SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "none": (),
    "fixed": ("value",),
    "basic": ("password",),
    "service_token": ("client_secret",),
    "token_file": (),
}

TYPES = ("none", "fixed", "basic", "service_token", "token_file")

#: Sign-in types that act as the gateway itself, never as a person: the same
#: credential whoever calls. Try it runs tools only behind these, so an admin
#: can never act with another person's account (ADR section 15). A client
#: certificate is a setting of every type and is service-level too. Types that
#: sign in as the calling person (release 4: ``user_account``,
#: ``token_exchange``, or passing on the caller's own token) must never be
#: added here; anything not listed is refused, so a new type fails closed.
SERVICE_LEVEL: frozenset[str] = frozenset(TYPES)


def acts_as_person(sign_in_type: str | None) -> bool:
    """Whether a sign-in of this type would act as the calling person (fails closed)."""
    return sign_in_type is not None and sign_in_type not in SERVICE_LEVEL


def secret_fields(settings: AnySettings) -> tuple[str, ...]:
    """The secrets these settings need, besides secret extra headers.

    A signed assertion needs a private key instead of a client secret, and a
    pasted client certificate needs its key.
    """
    fields = SECRET_FIELDS[settings.type]
    signed = getattr(settings, "send_credentials", None) == "private_key_jwt"
    if signed:
        fields = ("private_key",)
    if settings.client_cert_pem:
        fields = (*fields, "client_key")
    return fields


#: Settings added in release 2. Stored only by sign-ins that use them, so a
#: release 1 copy still reads every other sign-in during a rolling upgrade.
_FORMAT_2_FIELDS = (
    "client_cert_pem",
    "client_cert_file",
    "client_key_file",
    "signing_alg",
    "key_id",
)


def to_store(settings: AnySettings) -> tuple[dict, int]:
    """The settings as stored, and the lowest code format that reads them (ADR section 17).

    A release 1 copy refuses unknown fields, so a plain sign-in saved by
    release 2 must not carry the new ones, even empty. A sign-in that uses
    them is marked format 2, and older copies leave it out cleanly.
    """
    data = settings.model_dump(mode="json", exclude={"type"})
    uses_format_2 = bool(
        settings.type == "token_file"
        or getattr(settings, "send_credentials", None) == "private_key_jwt"
        or settings.client_cert_pem
        or settings.client_cert_file
    )
    if not uses_format_2:
        for name in _FORMAT_2_FIELDS:
            data.pop(name, None)
    return data, 2 if uses_format_2 else 1


class _Parser(BaseModel):
    settings: SignInSettings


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
        "token_file": TokenFileSettings,
    }
    return {
        name: {"settings": model.model_json_schema(), "secrets": list(SECRET_FIELDS[name])}
        for name, model in models.items()
    }
