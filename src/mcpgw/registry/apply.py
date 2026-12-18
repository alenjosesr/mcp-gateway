"""``mcpgw apply`` on the control side: one source's files become servers, sign-ins and apps.

Why this exists: ADR section 7, "Files and the UI don't fight". The rules:

* Adds and changes entries. Everything happens in one transaction: a problem
  anywhere changes nothing. A dry run is the same transaction, rolled back,
  so the plan it shows is exactly what a real run does.
* **A key changes only its own source's entries**, names only its own
  source's servers in rules (plus servers an admin added to the key), and
  uses only hosts its source may use. An address another source registered
  can't be registered again, in any spelling (``egress.normalise_url``).
* **Allowed hosts are the admin's boundary.** Files may add a host only if it
  is a DNS name (not an address, in any form), marked public, HTTPS only, and
  every address it resolves to right now is public. An internal host, an
  address or plain HTTP needs an admin to allow that host for the source in
  Settings first. Apply never changes a host's kind or plain-HTTP choice, and
  ``prune`` takes the source off the hosts its files no longer use, never
  deleting the host.
* **Servers from files are always reviewed.** A file may not set
  ``on_change: accept`` (new tools approved automatically), so a team can't
  approve its own tools. Only the local setup allows it, or an admin who
  switches that server to ``accept`` in the UI. A file that leaves
  ``on_change`` out leaves the admin's choice alone, and a file may always
  ask for ``review``. The admin's ``accept`` holds for the address and
  sign-in it was chosen for: a file that changes either switches it back to
  ``review``, or a team could point the server somewhere else.
* An app's rules are replaced as a whole.
* ``prune`` switches entries of the source that are missing from the files to
  ``pruned`` (never deletes them), and ``apply`` switches a ``pruned`` entry
  back on when it returns.
* **An admin's off sticks.** Only ``pruned`` is ever switched back on. ``off``
  (or ``draft``) is an admin's decision; ``apply`` updates the entry's other
  fields and leaves it off.
* Idempotent: an entry whose stored state already matches is not written, so
  a second ``apply`` changes nothing. That matters for sign-ins in particular:
  saving one throws its token away.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mcpgw.api.apps import _replace_rules, _rules_out
from mcpgw.api.deps import Principal
from mcpgw.crypto import Vault
from mcpgw.db.models import AllowedHost, App, Rule, Server, ServerCopy, SignIn
from mcpgw.egress import (
    LOCAL_HOST_NAMES,
    EgressDenied,
    HostRule,
    address_in_disguise,
    check_url,
    host_of,
    normalise_url,
)
from mcpgw.registry import files, secret_refs
from mcpgw.registry.changes import record
from mcpgw.sign_in import store
from mcpgw.sign_in.types import parse_settings, to_store


@dataclass
class Change:
    """One entry that is created, changed, switched on again or pruned."""

    action: str  # create, update, prune
    kind: str  # host, sign_in, server, app
    name: str
    fields: dict[str, dict] = field(default_factory=dict)

    def out(self) -> dict:
        """As the API returns it."""
        return {"action": self.action, "kind": self.kind, "name": self.name, "fields": self.fields}


@dataclass
class Result:
    """What ``apply`` did (or, in a dry run, would do)."""

    source: str
    changes: list[Change]
    unchanged: int
    notes: list[dict]
    missing: list[dict]


def secrets_changed(vault: Vault, row: SignIn, fresh: dict[str, str], settings: Any = None) -> bool:
    """Whether ``fresh`` secrets differ from the stored ones, after the usual trimming."""
    settings = settings or parse_settings({**row.settings, "type": row.type})
    cleaned = store.clean_secrets(row.type, settings, fresh)
    blob = vault.decrypt_json(row.secret) if row.secret else {}
    return cleaned["values"] != blob.get("values", {}) or cleaned["headers"] != blob.get(
        "headers", {}
    )


def _owner(row) -> str:
    return "was added in the UI" if row.source == files.UI_SOURCE else f"belongs to {row.source}"


def _rules(rules: list[dict]) -> list[dict]:
    """Rules in one order with sorted tools, so two equal sets compare equal."""
    out = []
    for r in rules:
        tools = r.get("tools", "all-approved")
        rule = {**r, "tools": tools if tools == "all-approved" else sorted(set(tools))}
        if rule.get("groups"):
            rule["groups"] = sorted(set(rule["groups"]))
        out.append(rule)
    return sorted(out, key=lambda r: json.dumps(r, sort_keys=True))


class Applier:
    """Applies one document for one admin key, inside the caller's transaction."""

    def __init__(self, session: AsyncSession, vault: Vault, key: Principal, *, local_setup: bool):
        self.session, self.vault, self.key, self.local_setup = session, vault, key, local_setup
        self.problems: list[dict] = []
        self.notes: list[dict] = []
        self.changes: dict[tuple[str, str], Change] = {}
        self.dns: dict[str, str | None] = {}  # host → why it fails the address check

    def _problem(self, loc: list, msg: str) -> None:
        self.problems.append({"loc": loc, "msg": msg})

    def _change(self, kind: str, name: str, action: str = "update") -> Change:
        return self.changes.setdefault((kind, name), Change(action, kind, name))

    def _set(self, row, kind: str, name: str, attr: str, value: Any, label: str | None = None):
        before = getattr(row, attr)
        if before != value:
            self._change(kind, name).fields[label or attr] = {"before": before, "after": value}
            setattr(row, attr, value)

    def _fail_if_problems(self) -> None:
        if self.problems:
            raise files.Problems(self.problems)

    async def run(self, raw: Any, *, prune: bool, dry_run: bool = False) -> Result:
        """Check everything, then change what differs. Raises ``files.Problems`` or ``Busy``.

        The slow part (DNS for the hosts the files may add) runs before the lock,
        which then covers only the reads and writes of shared rows. A dry run
        takes no lock: its plan may be a moment old, and it never blocks an apply.
        """
        doc = files.parse(raw)
        src = self.source = doc.source
        if src != self.key.source:
            raise files.Problems(
                [
                    {
                        "loc": ["source"],
                        "msg": f"this admin key belongs to {self.key.source}; "
                        f"it can't apply files of {src}",
                    }
                ]
            )
        self.problems = files.check(doc)
        self._fail_if_problems()
        self.users = files.used_by(doc)
        self.wanted_hosts = self._wanted_hosts(doc)
        if len(self.wanted_hosts) > MAX_HOSTS:
            raise files.Problems(
                [
                    {
                        "loc": ["servers"],
                        "msg": f"these files use {len(self.wanted_hosts)} hosts; "
                        f"one source may use at most {MAX_HOSTS}",
                    }
                ]
            )
        await self._resolve_hosts()
        if not dry_run:
            await self._lock()
        s = self.session
        self.servers = {r.name: r for r in (await s.scalars(select(Server))).all()}
        self.sign_ins = {r.name: r for r in (await s.scalars(select(SignIn))).all()}
        self.apps = {r.name: r for r in (await s.scalars(select(App))).all()}
        self.copies = {c.server_id: c for c in (await s.scalars(select(ServerCopy))).all()}
        self.hosts = {h.host: h for h in (await s.scalars(select(AllowedHost))).all()}
        self._check_owners(doc)
        await self._check_hosts()
        self._check_addresses(doc)
        self._check_rules(doc)
        self._check_on_change(doc)
        self._fail_if_problems()
        self._apply_hosts(doc)
        await self._apply_servers(doc)
        await self._apply_sign_ins(doc)
        self._link_sign_ins(doc)
        await self._apply_apps(doc)
        missing = self._prune(doc, prune)
        if prune:
            self._prune_hosts()
        self._fail_if_problems()
        actor = self.key.name  # "admin key <name> (<source>)"
        for c in self.changes.values():
            await record(
                s,
                actor=actor,
                action=f"apply-{c.action}",
                kind=c.kind,
                name=c.name,
                before={k: v.get("before") for k, v in c.fields.items()} or None,
                after={k: v.get("after") for k, v in c.fields.items()} or None,
            )
        in_doc = {(k, e.name) for k, sec in _KINDS for e in getattr(doc, sec)}
        unchanged = len(in_doc - set(self.changes))
        return Result(src, list(self.changes.values()), unchanged, self.notes, missing)

    # -- checks ------------------------------------------------------------------------

    def _check_owners(self, doc: files.FileDoc) -> None:
        for kind, section in _KINDS:
            existing = getattr(self, section)
            for i, entry in enumerate(getattr(doc, section)):
                row = existing.get(entry.name)
                if row is not None and row.source != self.source:
                    self._problem(
                        [section, i, "name"],
                        f"the {_LABEL[kind]} {entry.name} {_owner(row)}; this key can change "
                        f"only the entries of {self.source}",
                    )

    def _wanted_hosts(self, doc: files.FileDoc) -> dict[str, dict]:
        """Every host the files use, with the kind and plain-HTTP choice of its first server."""
        wanted: dict[str, dict] = {}
        by_name = {s.name: s for s in doc.servers}
        for i, s in enumerate(doc.servers):
            entry = wanted.setdefault(
                host_of(s.url),
                {"kind": s.host_kind, "allow_http": False, "loc": ["servers", i, "url"]},
            )
            entry["allow_http"] |= s.allow_http or s.url.lower().startswith("http:")
        users = files.used_by(doc)
        for i, si in enumerate(doc.sign_ins):
            if si.type != "service_token" or "token_url" not in si.settings:
                continue
            first = next((by_name[n] for n in users[si.name] if n in by_name), None)
            entry = wanted.setdefault(
                host_of(str(si.settings["token_url"])),
                {
                    "kind": first.host_kind if first else "internal",
                    "allow_http": False,
                    "loc": ["sign_ins", i, "settings", "token_url"],
                },
            )
            entry["allow_http"] |= str(si.settings["token_url"]).lower().startswith("http:")
        return wanted

    async def _lock(self) -> None:
        """Wait up to ``LOCK_WAIT_S`` for other applies, of any source; then ``Busy``.

        Applies share rows (a host's sources, names unique across sources), so two
        at once would lose an update or collide. They are rare, so one waits, but
        never without limit.
        """
        deadline = time.monotonic() + LOCK_WAIT_S
        lock = text("SELECT pg_try_advisory_xact_lock(hashtext(:k))")
        while not await self.session.scalar(lock, {"k": "mcpgw-apply"}):
            if time.monotonic() >= deadline:
                raise Busy("Another apply is running. Nothing was changed; try again.")
            await asyncio.sleep(0.2)

    async def _resolve_hosts(self) -> None:
        """Check the addresses of every host the files may add, all at once, before the lock."""
        hosts = [h for h, want in self.wanted_hosts.items() if not self._static_why(h, want)]
        found = await asyncio.gather(*(self._dns_problem(h) for h in hosts))
        self.dns = dict(zip(hosts, found, strict=True))

    async def _check_hosts(self) -> None:
        """Every host the files use must be allowed for this source, or be safe to add."""
        for host, want in self.wanted_hosts.items():
            row = self.hosts.get(host)
            if row is not None and self.source in row.sources:
                if want["allow_http"] and not row.allow_http:
                    self._problem(
                        want["loc"],
                        f"An admin must accept plain HTTP for host {host} for source "
                        f"{self.source} in Settings",
                    )
                continue
            if why := await self._why_not_add(host, want, row):
                self._problem(want["loc"], why)

    def _admin(self, what: str, host: str) -> str:
        return f"An admin must allow {what} {host} for source {self.source} in Settings"

    def _static_why(self, host: str, want: dict) -> str | None:
        """Why the files may not add ``host``, from its name and use alone."""
        if address_in_disguise(host):
            return self._admin("the address", host) + "; files can add only public DNS names"
        if want["kind"] != "public" or host in LOCAL_HOST_NAMES:
            return self._admin("internal host", host)
        if want["allow_http"]:
            return self._admin("plain HTTP to host", host)
        return None

    async def _dns_problem(self, host: str) -> str | None:
        """Why ``host`` fails the public-address check right now, or None."""
        try:
            await check_url(
                f"https://{host}/",
                {host: HostRule(host, "public", False)},
                local_setup=self.local_setup,
            )
        except EgressDenied as error:
            return str(error)
        return None

    async def _why_not_add(self, host: str, want: dict, row: AllowedHost | None) -> str | None:
        """Why the files may not add ``host`` themselves, or None if they may."""
        if why := self._static_why(host, want):
            return why
        if row is not None and (row.kind != "public" or row.allow_http):
            return self._admin("host", host)  # an admin's host with other settings: theirs
        problem = self.dns[host] if host in self.dns else await self._dns_problem(host)
        return f"{self._admin('host', host)}: {problem}" if problem else None

    def _check_addresses(self, doc: files.FileDoc) -> None:
        """An address another source registered can't be registered again, in any spelling."""
        theirs = {}
        for other in self.servers.values():
            copy = self.copies.get(other.id)
            if other.source != self.source and copy is not None:
                try:
                    theirs.setdefault(normalise_url(copy.url), other)
                except ValueError:
                    continue  # an old address with a password in it: never ours to match
        for i, s in enumerate(doc.servers):
            other = theirs.get(normalise_url(s.url))
            if other is not None and other.name != s.name:
                self._problem(
                    ["servers", i, "url"],
                    f"this address is already registered as the server {other.name}, "
                    f"which {_owner(other)}",
                )

    def _check_rules(self, doc: files.FileDoc) -> None:
        own = {s.name for s in doc.servers}
        extra = set(self.key.servers or [])
        for i, app in enumerate(doc.apps):
            for j, rule in enumerate(app.rules):
                loc = ["apps", i, "rules", j, "server"]
                row = self.servers.get(rule.server)
                if rule.server in own:
                    continue
                if row is None:
                    self._problem(loc, f"no server called {rule.server}")
                elif row.source != self.source and rule.server not in extra:
                    self._problem(
                        loc,
                        f"rules may name only servers of {self.source}; the server "
                        f"{rule.server} {_owner(row)}. An admin can add it to this key's servers",
                    )

    def _check_on_change(self, doc: files.FileDoc) -> None:
        """``on_change: accept`` approves new tools unseen: only an admin may switch it on."""
        if self.local_setup:
            return
        for i, s in enumerate(doc.servers):
            row = self.servers.get(s.name)
            kept = row is not None and row.on_change == "accept" and not self._moved(s, row)
            if s.on_change == "accept" and not kept:
                self._problem(
                    ["servers", i, "on_change"],
                    "on_change: accept needs an admin; servers from files are always reviewed. "
                    "An admin can switch this server to accept in the UI",
                )

    def _moved(self, s: files.ServerFile, row: Server) -> str | None:
        """What the files change of the server an admin chose ``accept`` for, if anything."""
        if (copy := self.copies.get(row.id)) is None or copy.url != s.url:
            return "address"
        current = next((r.name for r in self.sign_ins.values() if r.id == row.sign_in_id), None)
        return "sign-in" if current != s.sign_in else None

    # -- changes -----------------------------------------------------------------------

    def _apply_hosts(self, doc: files.FileDoc) -> None:
        """Add the public hosts the checks let through, or this source to them."""
        for host in self.wanted_hosts:
            row = self.hosts.get(host)
            if row is None:
                row = AllowedHost(host=host, kind="public", allow_http=False, sources=[self.source])
                self.session.add(row)
                self.hosts[host] = row
                self._change("host", host, "create").fields.update(
                    {"kind": {"after": "public"}, "sources": {"after": [self.source]}}
                )
            elif self.source not in row.sources:
                self._set(row, "host", host, "sources", sorted([*row.sources, self.source]))

    def _prune_hosts(self) -> None:
        """Take this source off the hosts its files no longer use. The host stays."""
        for host, row in self.hosts.items():
            if self.source in row.sources and host not in self.wanted_hosts:
                kept = [x for x in row.sources if x != self.source]
                self._set(row, "host", host, "sources", kept)

    def _kept_off(self, kind: str, row) -> None:
        if row.state == "pruned":
            self._set(row, kind, row.name, "state", "on")
        elif row.state != "on":
            self.notes.append(
                {
                    "kind": kind,
                    "name": row.name,
                    "msg": "switched off by an admin; apply leaves it off",
                }
            )

    async def _apply_servers(self, doc: files.FileDoc) -> None:
        now = datetime.now(UTC)
        for s in doc.servers:
            row = self.servers.get(s.name)
            values = {
                "title": s.title or s.name,
                "description": s.description,
                "owner": s.owner,
                "timeout_s": s.timeout_s,
                "hide_errors": s.hide_errors,
            }
            if s.on_change is not None:  # left out: an admin's choice stays
                values["on_change"] = s.on_change
            if row is None:
                values.setdefault("on_change", "review")
                row = Server(name=s.name, state="on", source=self.source, **values)
                self.session.add(row)
                await self.session.flush()
                copy = ServerCopy(server_id=row.id, url=s.url)
                self.session.add(copy)
                await self.session.flush()
                self.servers[s.name], self.copies[row.id] = row, copy
                self._change("server", s.name, "create").fields["url"] = {"after": s.url}
                continue
            # An admin's accept was chosen for this address and sign-in, not the next ones.
            moved = None if self.local_setup else self._moved(s, row)
            if moved and row.on_change == "accept":
                values["on_change"] = "review"
                self._change("server", s.name).fields["why"] = {
                    "after": f"auto-accept switched off: {moved} changed by {self.source}"
                }
            for attr, value in values.items():
                self._set(row, "server", s.name, attr, value)
            copy = self.copies[row.id]
            if copy.url != s.url:
                self._set(copy, "server", s.name, "url", s.url)
                copy.status, copy.failures, copy.tools_read_at = "new", 0, None
                copy.next_check_at = now
            self._kept_off("server", row)
            if ("server", s.name) in self.changes:
                row.updated_at = now

    async def _apply_sign_ins(self, doc: files.FileDoc) -> None:
        for i, s in enumerate(doc.sign_ins):
            loc = ["sign_ins", i]
            refs = dict(s.secrets or {})
            resolved: dict[str, str] = {}
            for name, ref in refs.items():
                try:
                    resolved[name] = secret_refs.resolve(ref)
                except secret_refs.RefError as error:
                    self._problem([*loc, "secrets", name], str(error))
            if len(resolved) != len(refs):
                continue
            settings = parse_settings({**s.settings, "type": s.type})
            row = self.sign_ins.get(s.name)
            try:
                if row is not None and not await self._sign_in_differs(row, s, settings, resolved):
                    continue
                saved = await store.save(
                    self.session,
                    self.vault,
                    row=row,
                    name=s.name,
                    kind=s.type,
                    settings_in=s.settings,
                    secrets=resolved,
                    used_by=self.users[s.name],
                )
            except store.SignInProblem as problem:
                self._problem(loc, str(problem))
                continue
            if row is None:
                self._change("sign_in", s.name, "create").fields["type"] = {"after": s.type}
            else:
                self._end_accept_if_redefined(saved)
            saved.source, saved.secret_refs = self.source, refs or None
            self.sign_ins[s.name] = saved

    def _end_accept_if_redefined(self, sign_in: SignIn) -> None:
        """A new type, settings or secret references make it another sign-in: accept ends.

        A new secret value behind the same reference is a rotation, not a move.
        """
        fields = self.changes[("sign_in", sign_in.name)].fields
        redefined = [f for f in fields if f in ("type", "secret_refs") or f.startswith("settings.")]
        if not redefined or self.local_setup:
            return
        for server in self.servers.values():
            if server.sign_in_id == sign_in.id and server.on_change == "accept":
                self._set(server, "server", server.name, "on_change", "review")
                self._change("server", server.name).fields.setdefault(
                    "why",
                    {
                        "after": f"auto-accept switched off: sign-in {sign_in.name} changed by "
                        f"{self.source}"
                    },
                )
                server.updated_at = datetime.now(UTC)

    async def _sign_in_differs(self, row: SignIn, s, settings, resolved: dict) -> bool:
        """Note what differs between the stored sign-in and the file; True if anything does."""
        fields = self._change("sign_in", s.name).fields
        if row.type != s.type:
            fields["type"] = {"before": row.type, "after": s.type}
        data, _ = to_store(settings)
        for key in sorted(set(row.settings) | set(data)):
            if row.settings.get(key) != data.get(key):
                before, after = row.settings.get(key), data.get(key)
                fields[f"settings.{key}"] = {"before": before, "after": after}
        if (row.secret_refs or {}) != (s.secrets or {}):
            fields["secret_refs"] = {"before": row.secret_refs, "after": s.secrets or None}
        if row.type == s.type and secrets_changed(self.vault, row, resolved, settings):
            fields["secrets"] = {"before": "(stored)", "after": "(new value)"}
        blob = self.vault.decrypt_json(row.secret) if row.secret else {}
        wanted = self.users[s.name]
        if sorted(row.used_by or []) != wanted:
            fields["used_by"] = {"before": sorted(row.used_by or []), "after": wanted}
        bound = blob.get("bound", {}).get("servers", {})
        urls = await store.server_urls(self.session, wanted)
        if bound != urls and "used_by" not in fields:
            fields["addresses"] = {"before": bound, "after": urls}
        if not fields:
            del self.changes[("sign_in", s.name)]
            return False
        return True

    def _link_sign_ins(self, doc: files.FileDoc) -> None:
        names = {s.name for s in doc.sign_ins}
        now = datetime.now(UTC)
        for s in doc.servers:
            row = self.servers[s.name]
            new = self.sign_ins.get(s.sign_in) if s.sign_in else None
            if s.sign_in and new is None:
                continue  # its sign-in failed; that problem is reported already
            if row.sign_in_id == (new.id if new else None):
                continue
            old = next((r for r in self.sign_ins.values() if r.id == row.sign_in_id), None)
            if old is not None and old.name not in names:
                store.unbind_server(self.vault, old, row.name)
            self._change("server", s.name).fields["sign_in"] = {
                "before": old.name if old else None,
                "after": s.sign_in,
            }
            row.sign_in_id = new.id if new else None
            copy = self.copies[row.id]
            copy.status, copy.failures, copy.next_check_at = "new", 0, now

    async def _apply_apps(self, doc: files.FileDoc) -> None:
        for a in doc.apps:
            row = self.apps.get(a.name)
            wanted = _rules([r.model_dump(exclude_none=True) for r in a.rules])
            values = {"title": a.title or a.name, "owner": a.owner}
            values["calls_per_minute"] = a.calls_per_minute
            if row is None:
                row = App(name=a.name, state="on", source=self.source, **values)
                self.session.add(row)
                await self.session.flush()
                self.apps[a.name] = row
                self._change("app", a.name, "create").fields["rules"] = {"after": wanted}
                await _replace_rules(self.session, row, a.rules)
            else:
                for attr, value in values.items():
                    self._set(row, "app", a.name, attr, value)
                self._kept_off("app", row)
                current = _rules(await _rules_out(self.session, row))
                if current != wanted:
                    self._change("app", a.name).fields["rules"] = {
                        "before": current,
                        "after": wanted,
                    }
                    await _replace_rules(self.session, row, a.rules)
            await self.session.flush()
            rules = await self.session.scalars(select(Rule).where(Rule.app_id == row.id))
            for rule in rules.all():
                rule.source = self.source

    def _prune(self, doc: files.FileDoc, prune: bool) -> list[dict]:
        """Switch missing entries to ``pruned``, or list them when ``prune`` is off."""
        missing = []
        for kind, section in _KINDS:
            listed = {e.name for e in getattr(doc, section)}
            for row in getattr(self, section).values():
                if row.source != self.source or row.name in listed:
                    continue
                state = getattr(row, "state", None)
                if kind == "sign_in":
                    if prune:
                        self.notes.append(
                            {
                                "kind": kind,
                                "name": row.name,
                                "msg": "not in the files; sign-ins have no off switch, so it "
                                "stays. Delete it in the UI once no server uses it",
                            }
                        )
                    continue
                if state != "on":
                    continue  # already pruned, or switched off by an admin
                if prune:
                    self._change(kind, row.name, "prune").fields["state"] = {
                        "before": "on",
                        "after": "pruned",
                    }
                    row.state = "pruned"
                else:
                    missing.append({"kind": kind, "name": row.name})
        return missing


class Busy(Exception):
    """Another apply held the lock for longer than ``LOCK_WAIT_S``. Nothing was changed."""


#: How long an apply waits for others before it gives up (409, try again).
LOCK_WAIT_S = 10.0
#: Hosts one source's files may use: each one costs a DNS lookup per apply.
MAX_HOSTS = 200
_KINDS = (("sign_in", "sign_ins"), ("server", "servers"), ("app", "apps"))
_LABEL = {"sign_in": "sign-in", "server": "server", "app": "app"}


async def apply(
    session: AsyncSession,
    vault: Vault,
    key: Principal,
    raw: Any,
    *,
    prune: bool,
    local_setup: bool,
    dry_run: bool = False,
) -> Result:
    """Apply one document in the caller's transaction. The caller commits or rolls back."""
    applier = Applier(session, vault, key, local_setup=local_setup)
    return await applier.run(raw, prune=prune, dry_run=dry_run)
