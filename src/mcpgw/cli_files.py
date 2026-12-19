"""``mcpgw apply``, ``mcpgw propose`` and ``mcpgw export``: what a pipeline runs against control.

Why this exists: ADR sections 7 and 12. Configuration lives in Git, and the
pipeline sends it to ``control`` with an admin key. These commands are thin:
they read files and print results; every check runs on ``control``, with the
same code as the UI. Settings come from the environment, so no secret ends up
on a command line:

* ``MCPGW_URL``: the control address, such as ``https://mcp.example.com``;
* ``MCPGW_ADMIN_KEY``, or ``--key-file`` with the key in it.

The key goes only to an ``https://`` address, or plain ``http://`` on this
computer (``localhost``, ``127.0.0.0/8``, ``::1``). Anything else needs
``--insecure-http``, and gets a warning: anyone on the way could read the key.

Exit codes, for CI:

* 0: done (or nothing to do);
* 1: the files, the key or its permissions are wrong; the message says how;
* 2: wrong command line;
* 3: control can't be reached, or failed; try again later;
* 4: ``propose --fail-if-pending`` and some definitions wait for review.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import yaml

OK, PROBLEM, UNREACHABLE, PENDING = 0, 1, 3, 4
SECTIONS = ("sign_ins", "servers", "apps")
_LABEL = {"host": "host", "sign_in": "sign-in", "server": "server", "app": "app"}


class CliError(Exception):
    """Stop with a message and an exit code."""

    def __init__(self, message: str, code: int = PROBLEM):
        super().__init__(message)
        self.code = code


# -- reading the files ------------------------------------------------------------------


def _lines(node: yaml.Node, path: tuple, out: dict, seen: frozenset = frozenset()) -> None:
    """Remember the line of every key and list item, by its path in the document."""
    if id(node) in seen:  # an alias that points back at itself
        return
    seen = seen | {id(node)}
    out.setdefault(path, node.start_mark.line + 1)
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            child = (*path, key.value)
            out.setdefault(child, key.start_mark.line + 1)
            _lines(value, child, out, seen)
    elif isinstance(node, yaml.SequenceNode):
        for i, value in enumerate(node.value):
            _lines(value, (*path, i), out, seen)


@dataclass
class Loaded:
    """One source's files merged into one document, and where each entry came from."""

    doc: dict = field(default_factory=dict)
    files: list[Path] = field(default_factory=list)
    #: (section, index in the merged list) → (file, index in that file); (key,) → (file, None)
    origins: dict[tuple, tuple[Path, int | None]] = field(default_factory=dict)
    lines: dict[Path, dict[tuple, int]] = field(default_factory=dict)

    def where(self, loc: list) -> str:
        """``servers.yaml:12`` for a problem location such as ``["servers", 3, "url"]``."""
        loc = [p for p in loc if p != "body"]
        path, local = self.files[0], tuple(loc)
        if len(loc) >= 2 and (loc[0], loc[1]) in self.origins:
            path, index = self.origins[(loc[0], loc[1])]
            local = (loc[0], index, *loc[2:])
        elif loc and (loc[0],) in self.origins:
            path = self.origins[(loc[0],)][0]
        lines = self.lines.get(path, {})
        for n in range(len(local), -1, -1):
            if local[:n] in lines:
                return f"{_show_path(path)}:{lines[local[:n]]}"
        return _show_path(path)


def _show_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def load(target: Path) -> Loaded:
    """Read one file, or every ``.yaml``/``.yml`` file under a folder, as one source."""
    if target.is_dir():
        found = sorted(p for p in target.rglob("*") if p.suffix in (".yaml", ".yml"))
        found = [p for p in found if p.is_file()]
    elif target.is_file():
        found = [target]
    else:
        raise CliError(f"{target} doesn't exist")
    if not found:
        raise CliError(f"no .yaml or .yml files in {target}")
    loaded = Loaded()
    first_source: tuple[str, Path] | None = None
    for path in found:
        text = path.read_text(encoding="utf-8")
        try:
            node = yaml.compose(text, Loader=yaml.SafeLoader)
            data = yaml.safe_load(text)
        except yaml.YAMLError as error:
            mark = getattr(error, "problem_mark", None)
            line = f":{mark.line + 1}" if mark else ""
            problem = getattr(error, "problem", None) or error
            raise CliError(f"{_show_path(path)}{line}: {problem}") from None
        if data is None:
            continue  # an empty file, or only comments
        if not isinstance(data, dict):
            raise CliError(f"{_show_path(path)}:1: a file holds source: and lists of entries")
        loaded.files.append(path)
        loaded.lines[path] = lines = {}
        _lines(node, (), lines)
        source = data.get("source")
        if source is None:
            raise CliError(f"{_show_path(path)}:1: source: is required: the name of your files")
        if first_source is None:
            first_source = (source, path)
            loaded.doc["source"] = source
        elif source != first_source[0]:
            raise CliError(
                f"{_show_path(path)}:{lines.get(('source',), 1)}: source {source} differs from "
                f"{first_source[0]} in {_show_path(first_source[1])}; apply each source on its own"
            )
        for key, value in data.items():
            if key == "source":
                continue
            if key in SECTIONS and isinstance(value, list):
                merged = loaded.doc.setdefault(key, [])
                for i, item in enumerate(value):
                    loaded.origins[(key, len(merged))] = (path, i)
                    merged.append(item)
            elif key not in loaded.doc:  # control reports what is wrong with it
                loaded.doc[key] = value
                loaded.origins[(key,)] = (path, None)
    if not loaded.files:
        raise CliError(f"every file in {target} is empty")
    return loaded


# -- talking to control -----------------------------------------------------------------


def _loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check_address(url: str, insecure_http: bool) -> None:
    """The admin key goes over HTTPS, or plain HTTP only on this computer or when asked."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise CliError("MCPGW_URL must be a full address such as https://mcp.example.com")
    if parts.scheme == "https" or _loopback(parts.hostname):
        return
    if not insecure_http:
        raise CliError(
            f"MCPGW_URL {url} is plain HTTP, so anyone on the way could read the admin key. "
            "Use https://, or pass --insecure-http if you must"
        )
    print(
        f"warning: sending the admin key to {parts.hostname} over plain HTTP (--insecure-http)",
        file=sys.stderr,
    )


def _client(key_file: str | None, insecure_http: bool = False) -> httpx2.Client:
    url = os.environ.get("MCPGW_URL", "").rstrip("/")
    if not url:
        raise CliError("set MCPGW_URL to the control address, such as https://mcp.example.com")
    _check_address(url, insecure_http)
    if key_file:
        try:
            key = Path(key_file).read_text(encoding="utf-8").strip()
        except OSError as error:
            raise CliError(f"can't read the key file {key_file}: {error.strerror}") from None
    else:
        key = os.environ.get("MCPGW_ADMIN_KEY", "").strip()
    if not key:
        raise CliError("set MCPGW_ADMIN_KEY, or pass --key-file, with an admin key from Settings")
    return httpx2.Client(base_url=url, headers={"Authorization": f"Bearer {key}"}, timeout=60)


def _call(client: httpx2.Client, method: str, path: str, **kwargs) -> httpx2.Response:
    """One request. Network trouble and server errors become exit code 3."""
    try:
        response = client.request(method, path, **kwargs)
    except httpx2.HTTPError as error:
        raise CliError(f"can't reach control at {client.base_url}: {error}", UNREACHABLE) from None
    if response.status_code >= 500:
        raise CliError(f"control failed ({response.status_code}); try again", UNREACHABLE)
    return response


def _refused(response: httpx2.Response) -> CliError:
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = response.text[:300]
    return CliError(f"refused ({response.status_code}): {detail}")


# -- apply ------------------------------------------------------------------------------


def _show(value: Any) -> str:
    if value is None:
        return "(none)"
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _rule(rule: dict) -> str:
    tools = rule.get("tools")
    text = f"{rule['server']}: {tools if isinstance(tools, str) else ', '.join(tools)}"
    return text + (f" (groups {', '.join(rule['groups'])})" if rule.get("groups") else "")


def plan_lines(result: dict) -> list[str]:
    """The plan as text lines: what was (or would be) created, changed and switched off."""
    out = [
        f"Source {result['source']}"
        + (": dry run, nothing was changed" if result["dry_run"] else "")
    ]
    marks = {"create": "+", "update": "~", "prune": "-"}
    verbs = {"create": "create", "update": "change", "prune": "switch off: not in the files"}
    for c in result["changes"]:
        mark, verb = marks[c["action"]], verbs[c["action"]]
        out.append(f"  {mark} {_LABEL[c['kind']]:<8} {c['name']}  {verb}")
        for name, v in c["fields"].items():
            if name == "rules":
                before = {_rule(r) for r in v.get("before") or []}
                after = {_rule(r) for r in v.get("after") or []}
                out += [f"      rule - {r}" for r in sorted(before - after)]
                out += [f"      rule + {r}" for r in sorted(after - before)]
            elif "before" in v:
                out.append(f"      {name}: {_show(v['before'])} -> {_show(v['after'])}")
            else:
                out.append(f"      {name}: {_show(v['after'])}")
    for note in result["notes"]:
        out.append(f"  ! {_LABEL[note['kind']]:<8} {note['name']}  {note['msg']}")
    if missing := result["missing"]:
        names = ", ".join(f"{_LABEL[m['kind']]} {m['name']}" for m in missing)
        out.append(f"  Not in these files: {names}. Apply with --prune to switch them off.")
    counts = {a: sum(c["action"] == a for c in result["changes"]) for a in marks}
    if not result["changes"]:
        out.append(f"No changes: everything matches the files ({result['unchanged']} entries).")
    else:
        summary = (
            f"{counts['create']} to create, {counts['update']} to change, "
            f"{counts['prune']} to switch off, {result['unchanged']} unchanged."
        )
        out.append(("Plan: " if result["dry_run"] else "Applied: ") + summary)
    return out


def cmd_apply(args) -> int:
    """Send the files to control and print the plan (or what was done)."""
    loaded = load(Path(args.file))
    with _client(args.key_file, args.insecure_http) as client:
        response = _call(
            client,
            "POST",
            "/api/apply",
            params={"prune": args.prune, "dry_run": args.dry_run},
            json=loaded.doc,
        )
    if response.status_code == 422:
        detail = response.json().get("detail")
        if isinstance(detail, list):
            for problem in detail:
                where = loaded.where(problem.get("loc", []))
                print(f"{where}: {problem.get('msg')}", file=sys.stderr)
            print(f"Nothing was changed: {len(detail)} problem(s).", file=sys.stderr)
            return PROBLEM
    if response.status_code == 409:  # a change at the same time: running again helps
        raise CliError(str(_refused(response)), UNREACHABLE)
    if response.status_code != 200:
        raise _refused(response)
    print("\n".join(plan_lines(response.json())))
    return OK


# -- propose ----------------------------------------------------------------------------


async def _read_tools(url: str, headers: dict[str, str]) -> list[dict]:
    """The tool list of a test address, as the MCP server sends it."""
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    async with Client(StreamableHttpTransport(url, headers=headers), timeout=30) as client:
        tools = await client.list_tools()
    return [t.model_dump(by_alias=True, exclude_none=True, mode="json") for t in tools]


def _headers(values: list[str]) -> dict[str, str]:
    headers = {}
    for value in values:
        name, sep, text = value.partition(":")
        if not sep or not name.strip():
            raise CliError(f"--header wants NAME: VALUE, found {value.split(':')[0]!r}")
        headers[name.strip()] = text.strip()
    return headers


_STATES = {"approved": "approved", "pending": "waits for review", "rejected": "rejected"}


def cmd_propose(args) -> int:
    """Read a test address's tools here and put them up for review on control."""
    headers = _headers(args.header or [])
    try:
        tools = asyncio.run(_read_tools(args.url, headers))
    except Exception as error:
        raise CliError(f"can't list the tools at {args.url}: {error}") from None
    with _client(args.key_file, args.insecure_http) as client:
        body = {"server": args.server, "url": args.url, "tools": tools}
        response = _call(client, "POST", "/api/propose", json=body)
    if response.status_code != 200:
        raise _refused(response)
    result = response.json()
    waiting = 0
    for t in result["tools"]:
        state = _STATES.get(t["state"], t["state"])
        print(f"  {t['tool']}: {state}" + (" (new)" if t["new"] else ""))
        for warning in t["refuses_old_inputs"]:
            print(f"      warning: {warning}")
        waiting += t["state"] != "approved"
    tail = f"{waiting} not approved yet; review them on Approvals." if waiting else "all approved."
    print(f"{len(result['tools'])} tools of {result['server']}: {tail}")
    return PENDING if waiting and args.fail_if_pending else OK


# -- export -----------------------------------------------------------------------------


class _Dumper(yaml.SafeDumper):
    """Multi-line text as ``|`` blocks, so a changed description is a readable diff.

    Never ``&id001`` anchors: two equal values would otherwise be written once
    or twice depending on whether they happen to be one object in memory.
    """

    def ignore_aliases(self, data: Any) -> bool:
        return True


def _text(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _text)

LOCK_HEADER = (
    "# Approved tool definitions, written by `mcpgw export`. Don't edit by hand: a change\n"
    "# here shows what reviewers approved since the last export. Non-ASCII characters are\n"
    "# written as escapes, so invisible ones can't hide in the review.\n"
)


def lockfile(data: dict) -> str:
    """The export as YAML: sorted keys, sorted lists, the same text for the same approvals."""
    servers = {
        server: {
            "tools": {
                tool: sorted(defs, key=lambda d: d["fingerprint"])
                for tool, defs in sorted(entry.get("tools", {}).items())
            }
        }
        for server, entry in sorted(data["servers"].items())
    }
    body = yaml.dump(
        {"source": data["source"], "servers": servers},
        Dumper=_Dumper,
        sort_keys=True,
        allow_unicode=False,
        default_flow_style=False,
    )
    return LOCK_HEADER + body


def cmd_export(args) -> int:
    """Write the approved definitions of the key's source as a lockfile."""
    with _client(args.key_file, args.insecure_http) as client:
        params = {"source": args.source} if args.source else {}
        response = _call(client, "GET", "/api/export", params=params)
    if response.status_code != 200:
        raise _refused(response)
    text = lockfile(response.json())
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"Wrote {args.output}")
    else:
        sys.stdout.write(text)
    return OK


def add_commands(sub) -> None:
    """Add apply, propose and export to the ``mcpgw`` command line."""
    key_help = "file with the admin key (default: the MCPGW_ADMIN_KEY variable)"
    http_help = "allow a plain http:// MCPGW_URL that isn't this computer (the key isn't encrypted)"
    apply = sub.add_parser("apply", help="make control match your files (needs an admin key)")
    apply.add_argument("-f", "--file", required=True, help="a YAML file, or a folder of them")
    apply.add_argument("--prune", action="store_true", help="switch off entries not in the files")
    apply.add_argument("--dry-run", action="store_true", help="show the plan, change nothing")
    apply.add_argument("--key-file", help=key_help)
    apply.add_argument("--insecure-http", action="store_true", help=http_help)
    apply.set_defaults(func=cmd_apply)
    propose = sub.add_parser("propose", help="put a test address's tools up for review")
    propose.add_argument("server", help="the server's name")
    propose.add_argument("--url", required=True, help="the test address, such as https://…/mcp")
    propose.add_argument(
        "--header", action="append", help="NAME: VALUE sent to the test address (repeatable)"
    )
    propose.add_argument(
        "--fail-if-pending", action="store_true", help="exit 4 while anything waits for review"
    )
    propose.add_argument("--key-file", help=key_help)
    propose.add_argument("--insecure-http", action="store_true", help=http_help)
    propose.set_defaults(func=cmd_propose)
    export = sub.add_parser("export", help="write the approved tool definitions (lockfile)")
    export.add_argument("--source", help="the source (default: the key's own)")
    export.add_argument("-o", "--output", help="write to this file instead of the screen")
    export.add_argument("--key-file", help=key_help)
    export.add_argument("--insecure-http", action="store_true", help=http_help)
    export.set_defaults(func=cmd_export)


def run(func, args) -> None:
    """Run a command and exit with its code; ``CliError`` prints its message."""
    try:
        code = func(args)
    except CliError as error:
        print(f"mcpgw {args.command}: {error}", file=sys.stderr)
        sys.exit(error.code)
    sys.exit(code)
