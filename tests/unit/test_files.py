"""Configuration in Git without a database: the format, secret references, the lockfile.

The integration tests (tests/integration/test_gitops.py) run the same code
against a real control process; these pin the rules one by one.
"""

from __future__ import annotations

import os
import random
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from mcpgw import egress, secret_files
from mcpgw.api.servers import ServerIn
from mcpgw.cli_files import CliError, load, lockfile, plan_lines
from mcpgw.egress import address_in_disguise, normalise_url
from mcpgw.registry import files, managed, secret_refs
from mcpgw.registry.apply import Applier
from mcpgw.schema_compat import refused_inputs

# -- reading files, with lines ----------------------------------------------------------


def write(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


SERVERS = """\
source: team-a
servers:
  - name: tickets
    url: https://tickets.example.com/mcp
  - name: docs
    url: https://docs.example.com/mcp
    titel: typo here
"""

APPS = """\
# only comments and an app
source: team-a
apps:
  - name: helper
    rules:
      - server: tickets
        tools: [get_ticket]
"""


def test_a_folder_becomes_one_document_and_problems_point_at_file_and_line(tmp_path):
    write(tmp_path, "b/servers.yaml", SERVERS)
    write(tmp_path, "a-apps.yml", APPS)
    write(tmp_path, "empty.yaml", "# nothing yet\n")
    write(tmp_path, "notes.txt", "not yaml")
    loaded = load(tmp_path)
    assert loaded.doc["source"] == "team-a"
    assert [s["name"] for s in loaded.doc["servers"]] == ["tickets", "docs"]
    assert loaded.doc["apps"][0]["rules"][0]["tools"] == ["get_ticket"]
    # The second server's typo is on line 7 of servers.yaml.
    assert loaded.where(["servers", 1, "titel"]).endswith("servers.yaml:7")
    # A location inside a value falls back to the nearest line we know.
    assert loaded.where(["body", "apps", 0, "rules", 0, "tools", "list[str]"]).endswith(
        "a-apps.yml:7"
    )
    assert loaded.where(["source"]).endswith("a-apps.yml:2")


def test_the_example_folder_is_valid_and_its_workflow_runs_the_plan_and_apply():
    examples = Path(__file__).parents[2] / "examples" / "gitops"
    doc = files.parse(load(examples / "support-platform").doc)
    assert files.check(doc) == []
    assert {s.name for s in doc.servers} == {"tickets", "docs"}
    text = (examples / "github-actions.yaml").read_text()
    workflow = yaml.safe_load(text)
    jobs = workflow["jobs"]
    # A pull request runs unreviewed code: it gets the plan-only key, and only dry runs.
    triggers = workflow.get("on") or workflow[True]  # YAML 1.1 reads a bare `on` as true
    assert set(triggers) == {"pull_request", "push"}
    assert workflow["permissions"] == {"contents": "read"}
    assert jobs["plan"]["permissions"] == {"contents": "read"}
    # The apply key lives in the production environment, used on pushes to main only.
    assert jobs["apply"]["environment"] == "production"
    assert "github.event_name == 'push'" in jobs["apply"]["if"]
    assert "refs/heads/main" in jobs["apply"]["if"]
    assert text.count("secrets.MCPGW_ADMIN_KEY") == 1
    keys = {"plan": "${{ secrets.MCPGW_PLAN_KEY }}", "apply": "${{ secrets.MCPGW_ADMIN_KEY }}"}
    for name, job in jobs.items():
        steps = job["steps"]
        # mcpgw at the pinned commit, from its lockfile: never uvx or a moving git ref.
        check = steps[0]["run"]
        mcpgw_checkout = next(s for s in steps if s.get("with", {}).get("path") == ".mcpgw")
        assert mcpgw_checkout["with"]["repository"] == "alenjosesr/mcp-gateway"
        assert mcpgw_checkout["with"]["ref"] == "${{ vars.MCPGW_REF }}"
        assert job["env"]["MCPGW_REF"] == "${{ vars.MCPGW_REF }}"
        assert steps.index(mcpgw_checkout) > 0  # after the check
        runs = [s for s in steps if "mcpgw" in s.get("run", "") and s is not steps[0]]
        assert [s["run"].split(" mcpgw")[0] for s in runs] == [
            "uv sync --locked --no-dev --project .mcpgw",
            "uv run --locked --no-dev --project .mcpgw",
        ]
        # The key is only in the step that runs mcpgw, not in the install or the job.
        assert "MCPGW_ADMIN_KEY" not in job["env"]
        assert [s.get("env", {}).get("MCPGW_ADMIN_KEY") for s in runs] == [None, keys[name]]
        # The check refuses anything but a full commit.
        for ref, ok in (("a" * 40, True), ("v1.2.0", False), ("main", False), ("A" * 40, False)):
            env = {"PATH": os.environ["PATH"], "MCPGW_REF": ref}
            done = subprocess.run(["bash", "-c", check], env=env, capture_output=True, text=True)
            assert (done.returncode == 0) is ok, (name, ref, done.stdout)
    assert "--dry-run" in jobs["plan"]["steps"][-1]["run"]
    assert jobs["apply"]["steps"][-1]["run"].endswith("apply -f gateway/ --prune")
    assert "uvx" not in text and "git+" not in text
    # Actions are pinned to full commits.
    uses = [s["uses"] for job in jobs.values() for s in job["steps"] if "uses" in s]
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses)


def test_files_of_two_sources_are_refused_with_both_names(tmp_path):
    write(tmp_path, "one.yaml", "source: team-a\n")
    write(tmp_path, "two.yaml", "\n\nsource: team-b\n")
    with pytest.raises(CliError, match=r"two.yaml:3: source team-b differs from team-a"):
        load(tmp_path)


def test_yaml_mistakes_name_the_line(tmp_path):
    path = write(tmp_path, "bad.yaml", "source: team-a\nservers:\n  - name: [unclosed\n")
    with pytest.raises(CliError, match=r"bad.yaml:4"):
        load(path)
    with pytest.raises(CliError, match="source: is required"):
        load(write(tmp_path, "nosource.yaml", "servers: []\n"))
    with pytest.raises(CliError, match=r"no \.yaml"):
        load(write(tmp_path, "nothing/readme.md", "x").parent)


# -- the document -----------------------------------------------------------------------


def problems_of(raw) -> list[dict]:
    with pytest.raises(files.Problems) as caught:
        files.parse(raw)
    return caught.value.items


def test_unknown_fields_are_refused_so_a_typo_never_widens_a_rule():
    """``tool:`` instead of ``tools:`` would otherwise mean "all approved tools"."""
    found = problems_of(
        {
            "source": "team-a",
            "apps": [{"name": "helper", "rules": [{"server": "x", "tool": ["a"]}]}],
        }
    )
    assert found == [
        {"loc": ["apps", 0, "rules", 0, "tool"], "msg": "Extra inputs are not permitted"}
    ]


def test_document_rules():
    assert problems_of({"servers": []})[0]["loc"] == ["source"]
    assert "the web UI" in problems_of({"source": "ui"})[0]["msg"]
    assert "lowercase" in problems_of({"source": "Team A"})[0]["msg"]
    found = problems_of({"source": "team-a", "apps": [{"name": "helper", "key_days": 30}]})
    assert "keys are secrets" in found[0]["msg"]
    found = problems_of({"source": "team-a", "servers": [{"name": "t", "url": "nope"}]})
    assert found[0]["loc"] == ["servers", 0, "url"] and "full address" in found[0]["msg"]
    found = problems_of({"source": "team-a", "sign_ins": [{"name": "Bad_Name", "type": "none"}]})
    assert found[0]["loc"] == ["sign_ins", 0, "name"]


def checked(raw) -> list[dict]:
    return files.check(files.parse(raw))


def test_checks_without_a_database():
    found = checked(
        {
            "source": "team-a",
            "sign_ins": [
                {
                    "name": "key",
                    "type": "fixed",
                    "settings": {"header": "X-Api-Key", "prefix": "${env:MCPGW_SECRET_TEAM_A__X}"},
                    "secrets": {"value": "plain-text-secret"},
                    "used_by": ["missing"],
                },
                {"name": "file", "type": "token_file", "settings": {"path": "team-b/token"}},
                {"name": "broken", "type": "service_token", "settings": {"client_id": "x"}},
            ],
            "servers": [
                {"name": "a", "url": "https://a.example.com/mcp", "sign_in": "nowhere"},
                {"name": "a", "url": "https://b.example.com/mcp"},
            ],
        }
    )
    by_loc = {tuple(p["loc"]): p["msg"] for p in found}
    assert "only under secrets" in by_loc[("sign_ins", 0, "settings", "prefix")]
    assert "must be a reference" in by_loc[("sign_ins", 0, "secrets", "value")]
    assert "no server called missing" in by_loc[("sign_ins", 0, "used_by", 0)]
    assert "inside the folder team-a/" in by_loc[("sign_ins", 1, "settings", "path")]
    assert "Field required" in by_loc[("sign_ins", 2, "settings", "token_url")]
    assert "no sign-in called nowhere" in by_loc[("servers", 0, "sign_in")]
    assert "listed twice" in by_loc[("servers", 1, "name")]


def test_a_sign_in_serves_the_servers_that_name_it():
    doc = files.parse(
        {
            "source": "team-a",
            "sign_ins": [{"name": "key", "type": "none", "used_by": ["b"]}],
            "servers": [
                {"name": "a", "url": "https://a.example.com/mcp", "sign_in": "key"},
                {"name": "b", "url": "https://b.example.com/mcp"},
            ],
        }
    )
    assert files.check(doc) == []
    assert files.used_by(doc) == {"key": ["a", "b"]}


# -- secret references ------------------------------------------------------------------


def test_environment_references_must_carry_the_source():
    assert secret_refs.check("team-a", "${env:MCPGW_SECRET_TEAM_A__TOKEN}") == (
        "env",
        "MCPGW_SECRET_TEAM_A__TOKEN",
    )
    for bad in (
        "${env:MCPGW_SECRET_TEAM_B__TOKEN}",
        "${env:MCPGW_SECRET_TEAM_A__}",  # nothing after the prefix
        "${env:HOME}",
        "${env:mcpgw_secret_team_a__token}",
        "prefix-${env:MCPGW_SECRET_TEAM_A__TOKEN}",
    ):
        with pytest.raises(secret_refs.RefError):
            secret_refs.check("team-a", bad)


def test_no_source_prefix_is_the_start_of_another_sources():
    """Source ``a`` must never reach ``a-b``'s variables, nor the other way round."""
    names = ["a", "a-b", "ab", "a-b-c", "b"]
    for one in names:
        for other in names:
            if one != other:
                assert not secret_refs.env_prefix(other).startswith(secret_refs.env_prefix(one))


def test_file_references_stay_in_the_sources_folder(tmp_path):
    for bad in (
        "${file:team-b/token}",
        "${file:team-a/../team-b/token}",
        "${file:/run/secrets/mcpgw/team-a/token}",
        "${file:team-a}",
        "${file:team-a-evil/token}",
    ):
        with pytest.raises(secret_refs.RefError):
            secret_refs.check("team-a", bad)
    assert secret_refs.check("team-a", "${file:team-a/sub/token}") == ("file", "team-a/sub/token")


def test_resolving_reads_the_environment_and_the_folder(tmp_path, monkeypatch):
    (tmp_path / "team-a").mkdir()
    (tmp_path / "team-a" / "token").write_text("s3cret\n")
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.write_text("not yours")
    (tmp_path / "team-a" / "link").symlink_to(outside)
    secret_files.use_folder(tmp_path)
    try:
        assert secret_refs.resolve("${file:team-a/token}") == "s3cret\n"
        with pytest.raises(secret_refs.RefError, match="outside the secrets folder"):
            secret_refs.resolve("${file:team-a/link}")
        monkeypatch.setenv("MCPGW_SECRET_TEAM_A__TOKEN", "from-env")
        assert secret_refs.resolve("${env:MCPGW_SECRET_TEAM_A__TOKEN}") == "from-env"
        monkeypatch.delenv("MCPGW_SECRET_TEAM_A__TOKEN")
        with pytest.raises(secret_refs.RefError, match="not set") as missing:
            secret_refs.resolve("${env:MCPGW_SECRET_TEAM_A__TOKEN}")
        assert "from-env" not in str(missing.value)
    finally:
        secret_files.use_folder(Path("/run/secrets/mcpgw"))
        outside.unlink()


# -- what an admin may still do ---------------------------------------------------------


def test_an_admin_may_switch_a_file_entry_off_and_back_on_but_not_a_pruned_one():
    entry = SimpleNamespace(source="team-a", state="on")
    assert managed.switch_problem("server", entry, "off") is None
    assert managed.switch_problem("server", entry, "draft") is not None
    assert managed.delete_problem("server", entry) is not None
    assert managed.edit_problem("server", entry) is not None
    entry.state = "off"
    assert managed.switch_problem("server", entry, "on") is None
    entry.state = "pruned"
    assert "Add it back" in managed.switch_problem("server", entry, "on")
    assert managed.delete_problem("server", entry) is None
    ui = SimpleNamespace(source="ui", state="pruned")
    assert managed.switch_problem("app", ui, "on") is None
    assert managed.edit_problem("app", ui) is None


# -- schema compatibility ---------------------------------------------------------------


def obj(props: dict, required=(), **extra) -> dict:
    return {"type": "object", "properties": props, "required": list(required), **extra}


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (obj({"a": {"type": "string"}}), obj({}), ["the property a was removed"]),
        (
            obj({"a": {"type": "string"}}),
            obj({"a": {"type": "string"}}, ["a"]),
            ["a is now required"],
        ),
        (
            obj({"n": {"type": "number"}}),
            obj({"n": {"type": "integer"}}),
            ["n no longer accepts number"],
        ),
        (
            obj({"s": {"type": ["string", "null"]}}),
            obj({"s": {"type": "string"}}),
            ["s no longer accepts null"],
        ),
        (obj({"x": {}}), obj({"x": {"type": "string"}}), ["x no longer accepts any type"]),
        (
            obj({"e": {"enum": ["a", "b"]}}),
            obj({"e": {"enum": ["a"]}}),
            ['e no longer accepts "b"'],
        ),
        (
            obj({"e": {"type": "string"}}),
            obj({"e": {"type": "string", "enum": ["a"]}}),
            ["e now accepts only"],
        ),
        (
            obj({}),
            obj({}, additionalProperties=False),
            ["no longer accepts properties it doesn't name"],
        ),
        (
            obj({"o": obj({"deep": {"type": "string"}})}),
            obj({"o": obj({})}),
            ["the property o.deep was removed"],
        ),
        (
            obj({"l": {"type": "array", "items": {"type": "number"}}}),
            obj({"l": {"type": "array", "items": {"type": "integer"}}}),
            ["l[] no longer accepts number"],
        ),
    ],
)
def test_narrower_input_schemas_are_reported(old, new, expected):
    found = refused_inputs(old, new)
    assert len(found) == len(expected), found
    for text, start in zip(found, expected, strict=True):
        assert start in text


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (obj({"n": {"type": "integer"}}), obj({"n": {"type": "number"}})),  # wider
        (obj({}), obj({"new": {"type": "string"}})),  # a new optional property
        (obj({"a": {"type": "string"}}, ["a"]), obj({"a": {"type": "string"}})),  # less required
        (obj({"e": {"enum": [1]}}), obj({"e": {"enum": [1, 2]}})),
        (
            obj({"u": {"anyOf": [{"type": "string"}]}}),
            obj({"u": {"type": "integer"}}),
        ),  # not checked
        (None, obj({"a": {"type": "string"}})),  # no old schema: nothing to compare
    ],
)
def test_compatible_or_unchecked_changes_say_nothing(old, new):
    assert refused_inputs(old, new) == []


# -- the lockfile -----------------------------------------------------------------------


def export_data(shuffle: bool) -> dict:
    defs = [
        {
            "fingerprint": fp,
            "exposed_name": "tickets_get_ticket",
            "fields": ["description", "name"],
            "definition": {
                "name": "get_ticket",
                "description": f"Get one ticket.\nVersion {fp}\u200b",
            },
        }
        for fp in ("b" * 64, "a" * 64)
    ]
    tools = {"get_ticket": defs, "search": [defs[0] | {"exposed_name": "tickets_search"}]}
    servers = {"tickets": {"tools": tools}, "docs": {"tools": {}}}
    if shuffle:
        rng = random.Random(7)
        items = list(servers.items())
        rng.shuffle(items)
        servers = dict(items)
        for entry in servers.values():
            for name in entry["tools"]:
                picked = rng.sample(entry["tools"][name], len(entry["tools"][name]))
                # Keys in another order too, as another JSON parser might give them.
                entry["tools"][name] = [
                    dict(
                        reversed(
                            {**d, "definition": dict(reversed(d["definition"].items()))}.items()
                        )
                    )
                    for d in picked
                ]
    return {"source": "team-a", "servers": servers}


def test_the_lockfile_is_the_same_text_for_the_same_approvals():
    text = lockfile(export_data(False))
    assert text == lockfile(export_data(True))
    data = yaml.safe_load(text)
    assert list(data["servers"]) == ["docs", "tickets"]
    assert [d["fingerprint"][0] for d in data["servers"]["tickets"]["tools"]["get_ticket"]] == [
        "a",
        "b",
    ]
    # An invisible character can't hide in the review: it is written as an escape.
    assert "\\u200B" in text and "\u200b" not in text
    assert data["servers"]["tickets"]["tools"]["get_ticket"][0]["definition"]["description"] == (
        "Get one ticket.\nVersion " + "a" * 64 + "\u200b"
    )


# -- the plan ---------------------------------------------------------------------------


def test_the_plan_says_what_changes_and_a_second_run_says_nothing():
    first = {
        "source": "team-a",
        "dry_run": True,
        "changes": [
            {
                "action": "create",
                "kind": "server",
                "name": "tickets",
                "fields": {"url": {"after": "https://t/mcp"}},
            },
            {
                "action": "update",
                "kind": "app",
                "name": "helper",
                "fields": {
                    "rules": {
                        "before": [{"server": "tickets", "tools": ["get_ticket"]}],
                        "after": [{"server": "tickets", "tools": "all-approved"}],
                    }
                },
            },
            {"action": "prune", "kind": "app", "name": "old", "fields": {}},
        ],
        "unchanged": 2,
        "notes": [{"kind": "server", "name": "legacy", "msg": "switched off by an admin"}],
        "missing": [],
    }
    text = "\n".join(plan_lines(first))
    assert "dry run, nothing was changed" in text
    assert "+ server   tickets  create" in text
    assert "rule - tickets: get_ticket" in text and "rule + tickets: all-approved" in text
    assert "- app      old  switch off" in text
    assert "! server   legacy  switched off by an admin" in text
    assert text.endswith("Plan: 1 to create, 1 to change, 1 to switch off, 2 unchanged.")
    second = first | {"dry_run": False, "changes": [], "notes": [], "unchanged": 5}
    assert plan_lines(second)[-1] == "No changes: everything matches the files (5 entries)."


# -- addresses: one spelling for comparing, and hosts files may not add ----------------


@pytest.mark.parametrize(
    "spelling",
    [
        "https://tickets.example.com/mcp",
        "HTTPS://Tickets.Example.COM/mcp",
        "https://tickets.example.com:443/mcp",
        "https://tickets.example.com/mcp/",
        "https://tickets.example.com//mcp",
        "https://tickets.example.com/mcp#part",
        "https://tickets.example.com./mcp",
        " https://TICKETS.example.com:443//mcp//#x ",
        # Dot segments, escapes of unreserved characters and the query.
        "https://tickets.example.com/./mcp",
        "https://tickets.example.com/a/../mcp",
        "https://tickets.example.com/../../mcp",
        "https://tickets.example.com/mcp/.",
        "https://tickets.example.com/mcp/x/..",
        "https://tickets.example.com/%6Dcp",
        "https://tickets.example.com/%6d%63%70",
        "https://tickets.example.com/a/%2E%2E/mcp",
        "https://tickets.example.com/%2e/mcp",
        "https://tickets.example.com/mcp?x=1",
        "https://tickets.example.com/mcp/?team=b#y",
    ],
)
def test_every_spelling_of_one_address_compares_equal(spelling):
    assert normalise_url(spelling) == "https://tickets.example.com/mcp"


@pytest.mark.parametrize(
    "other",
    [
        "http://tickets.example.com/mcp",
        "https://tickets.example.com:8443/mcp",
        "https://tickets.example.com/MCP",
        "https://tickets.example.com/mcp%2F",
        "https://tickets.example.com/m%20cp",
        "https://tickets.example.org/mcp",
    ],
)
def test_different_addresses_stay_different(other):
    assert normalise_url(other) != normalise_url("https://tickets.example.com/mcp")


def test_reserved_escapes_stay_escaped_in_one_case():
    upper = normalise_url("https://tickets.example.com/a%2Fb/mcp")
    assert upper == normalise_url("https://tickets.example.com/a%2fb/mcp")
    assert upper == "https://tickets.example.com/a%2fb/mcp"
    assert upper != normalise_url("https://tickets.example.com/a/b/mcp")


def test_ports_and_ipv6_keep_their_meaning():
    assert normalise_url("http://[::1]:80/mcp") == "http://[::1]/mcp"
    assert normalise_url("http://example.com:443/") == "http://example.com:443"


@pytest.mark.parametrize(
    "url", ["https://user:pw@tickets.example.com/mcp", "https://good.example.com@10.0.0.1/mcp"]
)
def test_a_user_name_or_password_in_an_address_is_refused(url):
    with pytest.raises(ValueError, match="user name or password"):
        normalise_url(url)
    with pytest.raises(ValidationError, match="user name or password"):
        ServerIn(name="tickets", url=url)


@pytest.mark.parametrize(
    "host",
    ["10.0.0.1", "[::1]", "::1", "2130706433", "0x7f.1", "0177.0.0.1", "127.1", "1.2.3.4."],
)
def test_addresses_in_any_form_are_recognised(host):
    assert address_in_disguise(host)


@pytest.mark.parametrize("host", ["tickets.example.com", "0x7f.example.com", "1password.com"])
def test_dns_names_are_not_addresses(host):
    assert not address_in_disguise(host)


async def test_files_may_add_a_host_only_if_it_is_a_public_https_name(monkeypatch):
    answers = {"tools.example.com": ["93.184.215.14"], "sneaky.example.com": ["10.1.2.3"]}

    async def resolve(host, port):
        return answers[host]

    monkeypatch.setattr(egress, "_resolve", resolve)
    monkeypatch.setattr(egress, "_PROXY", None)
    monkeypatch.setattr(egress, "_DNS", {})
    applier = Applier(None, None, SimpleNamespace(source="team-a"), local_setup=True)
    applier.source = "team-a"

    def public(**extra):
        return {"kind": "public", "allow_http": False, **extra}

    async def why(host, want, row=None):
        return await applier._why_not_add(host, want, row)

    assert await why("tools.example.com", public()) is None
    admin = "An admin must allow {} for source team-a in Settings"
    assert (await why("sneaky.example.com", public())).startswith(
        admin.format("host sneaky.example.com") + ": sneaky.example.com is marked public but "
        "resolves to the private address 10.1.2.3"
    )
    assert await why("tools.example.com", public(kind="internal")) == admin.format(
        "internal host tools.example.com"
    )
    assert await why("host.containers.internal", public()) == admin.format(
        "internal host host.containers.internal"
    )
    assert await why("tools.example.com", public(allow_http=True)) == admin.format(
        "plain HTTP to host tools.example.com"
    )
    for address in ("93.184.215.14", "1572395790", "0x5d.0xb8.0xd7.0x0e"):
        assert (await why(address, public())).startswith(admin.format(f"the address {address}"))
    # An admin's host with other settings is theirs to share; a plain public one isn't.
    theirs = SimpleNamespace(kind="internal", allow_http=False)
    assert await why("tools.example.com", public(), theirs) == admin.format(
        "host tools.example.com"
    )
    theirs = SimpleNamespace(kind="public", allow_http=True)
    assert await why("tools.example.com", public(), theirs) == admin.format(
        "host tools.example.com"
    )
    assert (
        await why("tools.example.com", public(), SimpleNamespace(kind="public", allow_http=False))
        is None
    )


@pytest.mark.parametrize("where", ["apply", "commit"])
async def test_a_collision_while_applying_is_a_409_and_nothing_changes(monkeypatch, where):
    from unittest.mock import AsyncMock

    from fastapi import HTTPException
    from sqlalchemy.exc import IntegrityError

    from mcpgw.api import gitops

    collision = IntegrityError("INSERT INTO server", {}, Exception("duplicate key"))
    result = SimpleNamespace(source="team-a", changes=[], unchanged=0, notes=[], missing=[])
    apply = AsyncMock(side_effect=collision) if where == "apply" else AsyncMock(return_value=result)
    monkeypatch.setattr(gitops.applying, "apply", apply)
    session = SimpleNamespace(rollback=AsyncMock(), commit=AsyncMock())
    if where == "commit":
        session.commit.side_effect = collision
    key = SimpleNamespace(permissions={"apply"})
    state = SimpleNamespace(vault=None, settings=SimpleNamespace(local_setup=False))
    with pytest.raises(HTTPException) as error:
        await gitops.apply_files(key, session, state, {"source": "team-a"})
    assert error.value.status_code == 409
    assert "run apply again" in error.value.detail
    session.rollback.assert_awaited()


async def test_one_source_may_use_at_most_200_hosts_and_none_is_looked_up_then(monkeypatch):
    from mcpgw.registry import apply as applying

    async def resolve(host, port):
        raise AssertionError("no DNS for a document that is refused anyway")

    monkeypatch.setattr(egress, "_resolve", resolve)
    servers = [
        {"name": f"s{i}", "url": f"https://h{i}.example.com/mcp", "host_kind": "public"}
        for i in range(applying.MAX_HOSTS + 1)
    ]
    applier = Applier(None, None, SimpleNamespace(source="team-a"), local_setup=False)
    with pytest.raises(files.Problems, match="use 201 hosts; one source may use at most 200"):
        await applier.run({"source": "team-a", "servers": servers}, prune=False)


async def test_an_apply_waits_for_another_only_so_long_and_a_dry_run_never_waits(monkeypatch):
    from unittest.mock import AsyncMock

    from mcpgw.registry import apply as applying

    monkeypatch.setattr(applying, "LOCK_WAIT_S", 0.3)
    monkeypatch.setattr(egress, "_PROXY", None)
    monkeypatch.setattr(egress, "_DNS", {})
    events = []

    async def resolve(host, port):
        events.append("dns")
        return ["93.184.215.14"]

    async def locked(*args, **kwargs):
        events.append("lock")
        return False  # another apply holds the lock all the time

    monkeypatch.setattr(egress, "_resolve", resolve)
    empty = SimpleNamespace(all=list)
    session = SimpleNamespace(
        scalar=AsyncMock(side_effect=locked), scalars=AsyncMock(return_value=empty)
    )
    key = SimpleNamespace(source="team-a", servers=[], name="admin key ci (team-a)")
    server = {"name": "s", "url": "https://tools.example.com/mcp", "host_kind": "public"}
    doc = {"source": "team-a", "servers": [server]}
    with pytest.raises(applying.Busy, match="Another apply is running"):
        await Applier(session, None, key, local_setup=False).run(doc, prune=False)
    # The slow DNS check ran before the lock, and the lock was tried again before giving up.
    assert events[0] == "dns" and events.count("lock") > 1
    session.scalar.reset_mock()
    applier = Applier(session, None, key, local_setup=False)
    await applier.run({"source": "team-a"}, prune=False, dry_run=True)
    assert session.scalar.await_count == 0


@pytest.mark.parametrize(
    ("changed", "local_setup", "after"),
    [
        (["secrets", "used_by", "addresses"], False, "accept"),  # a rotated secret: same sign-in
        (["settings.client_id"], False, "review"),
        (["secret_refs"], False, "review"),
        (["type"], False, "review"),
        (["settings.client_id"], True, "accept"),
    ],
)
def test_only_a_redefined_sign_in_ends_accept(changed, local_setup, after):
    server = SimpleNamespace(name="tickets", sign_in_id=1, on_change="accept", updated_at=None)
    other = SimpleNamespace(name="docs", sign_in_id=2, on_change="accept", updated_at=None)
    applier = Applier(None, None, SimpleNamespace(source="team-a"), local_setup=local_setup)
    applier.source, applier.servers = "team-a", {"tickets": server, "docs": other}
    applier._change("sign_in", "tickets-token").fields.update({f: {} for f in changed})
    applier._end_accept_if_redefined(SimpleNamespace(name="tickets-token", id=1))
    assert (server.on_change, other.on_change) == (after, "accept")


@pytest.mark.parametrize(
    "url",
    [
        "https://mcp.example.com",
        "http://localhost:8080",
        "http://LOCALHOST:8080",
        "http://127.0.0.1:8080",
        "http://127.8.9.10",
        "http://[::1]:8080",
    ],
)
def test_the_admin_key_goes_over_https_or_to_this_computer(monkeypatch, url):
    from mcpgw import cli_files

    monkeypatch.setenv("MCPGW_URL", url)
    monkeypatch.setenv("MCPGW_ADMIN_KEY", "mgwa_test")
    cli_files._client(None).close()


@pytest.mark.parametrize(
    "url",
    [
        "http://mcp.example.com",
        "http://10.0.0.5:8080",
        "http://localhost.example.com",
        "http://[::2]",
    ],
)
def test_plain_http_elsewhere_needs_insecure_http_and_warns(monkeypatch, capsys, url):
    from mcpgw import cli_files

    monkeypatch.setenv("MCPGW_URL", url)
    monkeypatch.setenv("MCPGW_ADMIN_KEY", "mgwa_test")
    with pytest.raises(cli_files.CliError, match="plain HTTP, so anyone on the way could read"):
        cli_files._client(None)
    cli_files._client(None, insecure_http=True).close()
    assert "warning: sending the admin key to" in capsys.readouterr().err
    for line in ("apply -f x", "propose s --url https://t/mcp", "export"):
        args = cli_files_parser().parse_args([*line.split(), "--insecure-http"])
        assert args.insecure_http is True


def cli_files_parser():
    import argparse

    from mcpgw import cli_files

    parser = argparse.ArgumentParser()
    cli_files.add_commands(parser.add_subparsers(dest="command"))
    return parser
