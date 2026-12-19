"""The file format for configuration in Git, and the checks that need no database.

Why this exists: ADR sections 7, 8 and 11. A team keeps its servers, sign-ins,
apps and rules in YAML files with a required ``source:``, and ``mcpgw apply``
sends them to ``control``. The entries are **the same bodies the admin API
takes** (``ServerIn``, ``SignInIn``, ``AppIn``, ``RuleIn``), so the UI and the
files share one validation path. Only five things differ, all on purpose:

* unknown fields are refused, so a typo such as ``tool:`` for ``tools:`` can't
  quietly turn a rule into "all approved tools";
* a server names its sign-in (``sign_in: tickets-token``) instead of creating
  one inline, because sign-ins have their own list;
* ``secrets:`` holds references only, never a value (``mcpgw.registry.secret_refs``);
* an app has no ``key_days``: keys are secrets, made in the UI, never in Git;
* a server's ``on_change`` has no default: left out, it keeps what an admin
  chose in the UI (``apply`` refuses ``accept`` from a file; see ``apply``).

Problems are collected with their location (``["servers", 2, "url"]``), so
the CLI can point at the file and line.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from mcpgw.api.apps import AppIn, RuleIn
from mcpgw.api.servers import ServerIn
from mcpgw.api.sign_ins import SignInIn
from mcpgw.names import check_name
from mcpgw.registry import secret_refs
from mcpgw.registry.managed import UI_SOURCE
from mcpgw.sign_in.types import parse_settings

SECTIONS = ("sign_ins", "servers", "apps")


class RuleFile(RuleIn):
    """A rule in a file: as in the API, with unknown fields refused."""

    model_config = ConfigDict(extra="forbid")


class AppFile(AppIn):
    """An app in a file: as in the API, without a key."""

    model_config = ConfigDict(extra="forbid")
    rules: list[RuleFile] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _no_keys(cls, data: Any) -> Any:
        if isinstance(data, dict) and "key_days" in data:
            raise ValueError("keys are secrets: make them in the UI, never in a file")
        return data


class ServerFile(ServerIn):
    """A server in a file: as in the API, naming its sign-in from the same files."""

    model_config = ConfigDict(extra="forbid")
    sign_in: str | None = Field(default=None, description="Name of a sign-in in these files")
    on_change: Literal["review", "accept"] | None = Field(
        default=None,
        description="Left out: new servers are reviewed, and an admin's choice in the UI stays",
    )


class SignInFile(SignInIn):
    """A sign-in in a file: as in the API; ``secrets`` holds references only."""

    model_config = ConfigDict(extra="forbid")

    _name = field_validator("name")(classmethod(lambda cls, v: check_name("Sign-in", v)))


class FileDoc(BaseModel):
    """One source's files, merged: what ``mcpgw apply`` sends."""

    model_config = ConfigDict(extra="forbid")
    source: str
    sign_ins: list[SignInFile] = Field(default_factory=list)
    servers: list[ServerFile] = Field(default_factory=list)
    apps: list[AppFile] = Field(default_factory=list)

    @field_validator("source")
    @classmethod
    def _source(cls, value: str) -> str:
        check_name("Source", value)
        if value == UI_SOURCE:
            raise ValueError("the source 'ui' means the web UI; give your files their own name")
        return value


class Problems(Exception):
    """Everything wrong with the files, each with a location. Nothing was changed."""

    def __init__(self, items: list[dict]):
        self.items = items
        super().__init__("; ".join(f"{'.'.join(map(str, p['loc']))}: {p['msg']}" for p in items))


def _message(item: dict) -> str:
    return str(item["msg"]).removeprefix("Value error, ")


def parse(raw: Any) -> FileDoc:
    """Validate the document's shape. Raises ``Problems`` with every location at once."""
    try:
        return FileDoc.model_validate(raw)
    except ValidationError as error:
        raise Problems(
            [{"loc": list(e["loc"]), "msg": _message(e)} for e in error.errors()]
        ) from None


def _references_outside_secrets(value: Any, path: list) -> list[list]:
    """Where a ``${…}`` appears outside ``secrets:``. It would be sent as it is."""
    if secret_refs.is_ref(value):
        return [path]
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in _references_outside_secrets(v, [*path, k])]
    if isinstance(value, list):
        return [p for i, v in enumerate(value) for p in _references_outside_secrets(v, [*path, i])]
    return []


def check(doc: FileDoc) -> list[dict]:
    """Checks that need only the document: names used twice, references, settings, links.

    ``check`` doesn't read the database or a secret. ``apply`` does the rest
    (other sources' entries, hosts, addresses) and reads the secrets.
    """
    problems: list[dict] = []

    def add(loc: list, msg: str) -> None:
        problems.append({"loc": loc, "msg": msg})

    for section in SECTIONS:
        seen: dict[str, int] = {}
        for i, entry in enumerate(getattr(doc, section)):
            if entry.name in seen:
                add([section, i, "name"], f"{entry.name} is listed twice")
            seen.setdefault(entry.name, i)
    server_names = {s.name for s in doc.servers}
    sign_in_names = {s.name for s in doc.sign_ins}
    for i, s in enumerate(doc.sign_ins):
        loc = ["sign_ins", i]
        for path in _references_outside_secrets(s.settings, [*loc, "settings"]):
            add(path, "references work only under secrets:")
        for field, value in (s.secrets or {}).items():
            try:
                secret_refs.check(doc.source, value)
            except secret_refs.RefError as error:
                add([*loc, "secrets", field], str(error))
        try:
            settings = parse_settings({**s.settings, "type": s.type})
        except ValidationError as error:
            for e in error.errors():
                # ("settings", "<type>", field...) → the field inside settings
                where = [*loc, "settings", *e["loc"][2:]] if len(e["loc"]) > 1 else [*loc, "type"]
                add(where, _message(e))
            settings = None
        if settings is not None:
            for field in ("path", "client_cert_file", "client_key_file"):
                if name := getattr(settings, field, None):
                    try:
                        secret_refs.check_path(doc.source, name)
                    except secret_refs.RefError as error:
                        add([*loc, "settings", field], str(error))
        for j, server in enumerate(s.used_by):
            if server not in server_names:
                add([*loc, "used_by", j], f"no server called {server} in these files")
    for i, s in enumerate(doc.servers):
        if s.sign_in is not None and s.sign_in not in sign_in_names:
            add(
                ["servers", i, "sign_in"],
                f"no sign-in called {s.sign_in} in these files; apply all files of "
                f"{doc.source} together",
            )
    return problems


def used_by(doc: FileDoc) -> dict[str, list[str]]:
    """Each sign-in's servers: the ones it lists, plus the ones that name it."""
    out = {s.name: set(s.used_by) for s in doc.sign_ins}
    for server in doc.servers:
        if server.sign_in in out:
            out[server.sign_in].add(server.name)
    return {name: sorted(servers) for name, servers in out.items()}
