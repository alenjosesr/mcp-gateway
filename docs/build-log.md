# Build log

This is the running record of how mcp-gateway was built: each step, what
failed, why, and what we changed. When something breaks later, search this
file first. Entries are in the order they happened: 1 to 22 are release 1, 23
to 32 release 1.1, and 33 onward release 2.

Format of each entry: **what we did → what happened → what we changed**.

---

## 1. Checking the ground (FastMCP 4 spike)

**What we did.** Before writing product code, a 60-line throwaway gateway:
a FastMCP 4.2.10 server with a custom `Provider` that serves `ProxyTool`s built
from stored definitions, a `TokenVerifier` for app keys, and an `auth` check on
each tool. A sample backend echoed the headers it received.

**What happened.** It worked on both protocol eras (2025-11-25 and 2026-07-28):

- a tool hidden by a rule and a tool that doesn't exist both return
  `Unknown tool: '<name>'`, so the ADR's "the first two must match" holds;
- the app's key never reached the backend (with `forward_incoming_headers=False`);
- a modern app talked to a backend pinned to the old handshake (`mode="legacy"`).

**Findings that shaped the code.**

| Finding | Where it matters |
|---|---|
| FastMCP's default proxy client *mirrors the app's protocol era*. The ADR wants the server's era. | `upstream.proxy_client` pins `mode` to the protocol stored by the health check |
| `mcp.types` has no `MODERN_PROTOCOL_VERSIONS`; it lives in the separate `mcp_types.version` package | `upstream.py` imports it from there |
| FastMCP forwards *all* request `_meta` except connection keys. The ADR allows only progress and tracing | `gateway/tool._filter_meta` removes the rest before the proxy reads it |
| FastMCP also looks tools up by a hash of their name (`get_tool_by_hash`) | `SnapshotProvider._get_tool_by_hash` returns `None`, so there is one lookup path and the rule check can't be skipped |
| `RequestStateSecurity` needs shared keys for multi-copy setups, or a question in the middle of a call fails on another copy | `Vault.derive("request-state")` derives them from the encryption key (HKDF), so there is still one key file |

## 2. Package layout and schema

**What we did.** Wrote `settings.py`, `crypto.py`, `db/models.py` (19 tables
from ADR section 17) and generated the first Alembic migration with
`alembic revision --autogenerate` against an empty Postgres 18.

**What happened.** The generated file needed two hand edits: `call_log` must be
`PARTITION BY RANGE (ts)` with a default partition, and the indexes for the
Activity page and the health-check queue. Removing Alembic's comment lines also
broke the indentation of the first statement.

**What we changed.** Edited `0001_initial_schema.py` by hand and ran
`ruff format` on it. Lesson: after editing a generated migration, run
`python -c "import ast; ast.parse(open(f).read())"` before anything else.

## 3. Port 8080 already taken on the build machine

**What happened.** The first `mcpgw serve` started, migrated, printed the
admin link, then failed: `[Errno 48] address already in use` on 8080. Another
local Podman container (via `gvproxy`) held the port.

**What we changed.** Nothing in the product: `MCPGW_PORT` and
`MCPGW_PUBLIC_URL` already cover it. The local dev environment uses 8090. The
compose file publishes `${MCPGW_HTTP_PORT:-8080}` so others can do the same.

## 4. First end-to-end call: the HTTP client factory

**What we did.** A script that sets the admin password, adds the `tickets`
sample (service token with custom header names) and the `docs` sample (fixed
key), approves the tools, creates an app and calls through `/mcp`.

**What happened.** Test failed with
`_transport.<locals>.with_timeout() got an unexpected keyword argument 'follow_redirects'`.
FastMCP's `StreamableHttpTransport` calls a custom `httpx_client_factory` with
`follow_redirects=True`. Its comment says httpx strips `Authorization` on
cross-origin redirects; but httpx does **not** strip custom headers such as
`X-Api-Key`, which is exactly the leak the ADR warns about.

**What we changed.** Our factories accept `**_ignored` and always set
`follow_redirects=False` (`egress.make_http_client_factory`, `upstream._transport`).
A contract test guards this (see the tests section).

**Result.** Full flow works: token fetched with custom header names, 6 + 2
tools listed and held for review, approved, served from storage; hidden tools
answer `Unknown tool`; the token the server echoed comes back to the app as
`Bearer ***`; the call log names the missing rule for refused calls.

## 5. Settings: comma-separated hosts

**What happened.** The first test run's gateways didn't start:
`error parsing value for field "allowed_hosts" from source "EnvSettingsSource"`.
pydantic-settings tries to JSON-decode list fields from the environment
*before* our validator can split `a:1,b:2`.

**What we changed.** `allowed_hosts: Annotated[list[str], NoDecode]`. The test
helper now prints the process output when a copy doesn't start, so a failure
like this shows its cause at once instead of a 40-second timeout.

## 6. "Test" didn't re-read the tools (found by invariant test 3)

**What happened.** After a server changed a tool description, pressing Test
didn't hide the tool. The changed text never reached an app, so this wasn't a
leak, but the change stayed unnoticed for up to 5 minutes. The scheduled check
only re-reads tools every 5 minutes, and Test went through the same code.

**What we changed.** `HealthChecker.check(read_tools=True)` for Test. The timer
keeps the ADR's schedule: on the first check, after an outage, on a version
change, and every 5 minutes.

## 7. A 401 from the server looked like any other error (found by a resilience test)

**What happened.** The "server cancels our token early → renew once and retry"
path never ran. The MCP SDK turns an HTTP 401 into
`MCPError(-32603, "Server returned an error response")`, so the status code is
gone by the time the exception reaches us.

**What we changed.** `upstream.StatusLog`: an httpx response hook on our own
client records every status code of the connection. `classify()` reads it
first. Health checks use it too, to tell "the server refused the sign-in" from
"the server is down". Test: the token service revokes every token, and the next
call still succeeds with exactly one new fetch.

## 8. The admin couldn't accept HTTP when changing an address

**What happened.** Changing the docs server's address to `localhost` added
`localhost` as an allowed host with HTTPS required (correct), but the API had
no way to accept HTTP for it in the same step, so the server was marked down.

**What we changed.** `PATCH /api/servers/{name}` accepts `allow_http`.

## 9. Readable sign-in errors

**What happened.** A bad settings body returned Pydantic's raw multi-line error.

**What we changed.** `sign_in.store.readable()` turns it into
`token_url: Field required; header: Extra inputs are not permitted`.

## 10. Model and migration drifted (found by the schema test)

**What happened.** `test_migration_matches_models` (Alembic's
`compare_metadata`) reported six indexes in the migration but not in the models.

**What we changed.** Declared them in the models' `__table_args__`. The test
stays: any future drift fails the build.

## 11. Tests raced the key propagation

**What happened.** In the full run, two tests failed at `initialize` with 401:
they used an app key a few milliseconds after creating it, before the copies
had reloaded. That's the ADR's normal behaviour ("within a second"), not a bug.

**What we changed.** `Stack.add_app` waits until every copy accepts the key.
Separately, `test_switching_off_reaches_all_copies_fast` checks the other
direction: switching an app off is refused by both copies within 3 seconds.

## 12. A `noqa` comment swallowed two arguments

**What happened.** After adding `# noqa: S106` to the *middle* of a line in
`AppKeyVerifier`, `ruff format` kept the rest of that line inside the comment:
`client_id` and `scopes` were gone and every `/mcp` request failed with 500.
18 tests failed at once, which is how we found it within a minute.

**What we changed.** Restored the arguments. Lesson: put a `noqa` only at the
end of a line that has nothing after it, and run the tests after formatting.

## 13. The Podman machine's disk was full

**What happened.** The first `podman build` stopped in `npm ci` with
`ENOSPC: no space left on device`. The Podman machine's 93 GB disk was at 100%.
Our own share: 26 Postgres volumes of about 72 MB each, left by the test helper.
It removed containers with `podman rm -f`, and the official Postgres image
declares a volume, so every test run leaked one. With the disk full,
even `podman volume rm` failed (`unable to open database file`), because Podman
couldn't write its own database.

**What we changed.**
- To get going again: emptied one of our own leaked volumes' `_data` folder
  inside the machine (`podman machine ssh`), which gave Podman room to remove
  the rest the normal way. Only volumes created by this build, not in use, were
  touched.
- `tests/helpers.Postgres` now runs Postgres with `--tmpfs /var/lib/postgresql`
  and removes it with `podman rm -f -v`. Test databases live in memory and leave
  nothing behind.
- How to check: `podman system df` and `podman volume ls --filter dangling=true`.

## 14. docker-compose didn't find the Containerfile; OCI images have no HEALTHCHECK

**What happened.** On this machine, `podman compose` runs the external
`docker-compose`, which looks only for a file called `Dockerfile`:
`unable to evaluate symlinks in Dockerfile path`. Separately, Podman builds OCI
images, which have no `HEALTHCHECK` field, so the image's check was ignored with
a warning. Building with `--format docker` to keep it made Podman rebuild every
layer, which filled the disk again (entry 13).

**What we changed.** Every `build:` in `compose.yaml` names
`dockerfile: Containerfile`. The health checks moved from the image to
`compose.yaml` (gateway: `/readyz`; samples: their port). Kubernetes uses its
own probes anyway. `make e2e` builds the images once with `make image`, then
starts the stack without `--build`.

## 15. A second revocation within a minute wasn't renewed (found by running E2E twice)

**What happened.** The E2E suite passed on a fresh stack and failed when run
again 30 seconds later. Each run makes the token service revoke every token.
On the second run, copy 2 got a `401` and gave up: "renew after a refusal at
most once a minute" counted per *sign-in*, and the first run had used up that
minute. Calls failed until the background renewal, up to a minute later.

The ADR says "at most one such renewal **per token** per minute, so a server
that always says `401` can't flood the token service".

**What we changed.** The keeper notes which token a server has accepted
(`TokenKeeper.worked`, set after each successful call and health check). A
token that worked and is now refused was revoked: it is renewed at once. A token
refused on first use points to a server that always says `401`: those renewals
stay limited to one a minute. A server that always says `401` never accepts a
token, so fetches stay capped.

Health checks now follow the same rule: on a `401` they renew once and try
again, instead of marking the server `sign_in_failed`.

**Tests.** `test_second_revocation_within_a_minute_is_renewed_too`: both
copies, two revocations in a row, one fetch each, no failed call. It fails
without the fix. The E2E renewal test now checks the fetch count across both
copies (copy 1 picks up copy 2's new token from the database).

## 16. Test said "refused (401)" while the real reason was a backoff

**What happened.** After `make e2e` recreated the containers, the first Test
of tickets reported "The server refused the sign-in (401)". Compose had
replaced the old gateways and the token service at the same time. An old
gateway's fetch failed while the token service was down, which stored a
shared backoff in Postgres. The new gateways honoured it and couldn't renew
the refused token. The health check swallowed that reason.

**What we changed.**
- The health check shows it: "The server refused the token, and renewing it
  failed: <reason>".
- `compose.yaml`: the gateways depend on the token service being healthy, so
  compose starts them after it and stops them before it.

**Verified.** `make down-e2e && make e2e` and then `make e2e` again: 4 passed
both times.

## 17. API gaps found while building the UI

The UI agent built every page against the real API, and reported what the
UI had to work around. Fixed in the API:

| What happened | What we changed |
|---|---|
| A bad sign-in name (`Bad_Name`), or a server name over 32 characters (its default sign-in name `<name>-sign-in` then breaks the 40-character limit), gave a 500 | A 400 with the naming rule; long server names get the server's own name as the default |
| `PATCH /api/servers/{name}` accepted `url: "foo"` and stored an empty allowed host | The same address check as when creating a server |
| A server's sign-in couldn't be changed after it was created | `PATCH` takes `sign_in` (a name, or `null` for none). A secret that is sent as it is must be entered again |
| Deleting or moving a server left its name in the old sign-in's `used_by`, and its address among the addresses that sign-in may send to | `store.unbind_server` |
| A rename on approval only checked names on the same server, so `tickets` could publish `docs_search` | The name must start with `{server}_` (ADR section 6). ASCII letters only, since `isalnum()` accepted look-alike letters |
| `/api/activity/changes` rows had no ID; server tools had no `destructive` flag | Both added |
| `GET /api` (exactly) returned the UI's `index.html` | JSON 404, like every other unknown `/api` path |

**Tests.** `tests/integration/test_admin_api.py`, 6 tests.

## 18. Independent reviews: the call path

Two reviewers read the code without knowing our conclusions: one for
correctness, one for security. Each finding was checked against the code and
FastMCP's source before it was fixed. Each fix below has a test that fails
without it (checked by switching the fix off).

**A server could reach the app's model, folders and links (high).** On the
newest protocol (2026-07-28) a server's questions come back as the *result*
of the call (`InputRequiredResult`), and FastMCP hands that to the app as it
is. Our handlers that refuse sampling, roots and links only run on the older
handshake. A server could put text in front of the app's model and read its
answer, or read the app's folder list. **Fix:** `GatewayTool._screen_asks`
passes only form questions, with `[server]` in front, and refuses the call
otherwise.

Related finding: on the older handshake a server can't ask anything at all
mid-call. That needs a session, and gateway copies keep none (ADR D5). The
call fails cleanly with "no back-channel", and nothing reaches the app.

**`_meta` was never filtered.** FastMCP calls `run(arguments)` without a
context. The proxy then reads `get_context()`, so our filter cleaned nothing,
and `user: ceo@example.com` reached the server. The old test checked HTTP
headers, but `_meta` isn't sent as a header. **Fix:** filter the context
FastMCP really uses. The new test reads the `_meta` the server received.

**A server's error text "401 Unauthorized" counted as our token being
refused.** `classify` matched strings anywhere in the exception chain. A
server reporting a 401 from some API *it* called made us renew our token (at
once, as for a revoked token) and run the tool a second time. **Fix:** only
the HTTP status of our own connection counts.

**One long tool name stopped the call log.** An app picks the tool name; an
unknown one is logged as sent. Over 200 characters, Postgres refused the
batch, and the writer put it back and retried every second, forever.
**Fix:** fields are cut to their column size. A batch Postgres refuses for
its data is retried row by row, and the bad rows are dropped and counted.

**Smaller fixes.**
- Credentials are masked in every content type (embedded resources, links)
  and in the result's `_meta`, not only in text.
- Server log messages are no longer passed to apps: FastMCP would forward
  them before we could mask them.
- The call log keeps the error *kind* (`MCPError, MCP error -32603`), not the
  server's message, which may repeat arguments (invariant 7).
- `run` checks the rule again, against the snapshot it actually uses
  (invariant 1).
- A health check result for an address or sign-in that changed during the
  check is thrown away, so an old address can't mark a new one "up".

**Not changed, on purpose.**
- Pending definitions can flap when two copies of a server offer different
  versions. Release 1 has one address per server, so this arrives with
  release 3.
- Progress messages are still passed on, unmasked: the ADR keeps progress
  tokens, and FastMCP's forwarder can't be wrapped without copying its
  internals.

**Tests.** `tests/integration/test_call_path.py` (12 tests, both protocol
eras) and `tests/unit/test_call_path_unit.py`.

## 19. Independent reviews: token renewal

All six findings were real. Each new integration test failed before its fix.

**What happened.**
- A failed fetch with no stored token raised `SignInFailed` *inside* the
  transaction. The failure count, the next attempt time, and even the new
  token row were rolled back. So the backoff, the 15-minute "keeps being
  refused" wait and its alert never took effect, and N waiting calls made N
  fetches one after another.
- The driver's 6 s `command_timeout` also applied to the lock wait. A copy
  waiting for another copy's renewal (whose fetch may take 10 s) gave up on
  its own side with a bare `TimeoutError`. That counted as "Postgres is down",
  so the copy fetched without the lock, which is the double fetch the lock
  exists to prevent. And with `statement_timeout == lock_timeout`, Postgres
  reported 57014, not 55P03, so the "waited too long" path never ran either.
- With Postgres and the token service both away, every call waited for both
  time limits. A token fetched just before a failed commit was fetched again.
- The token row had no sign-in version. After an admin saved new settings, a
  copy that hadn't reloaded yet could store a token fetched with the old
  secret, and the others would adopt it.
- An admin save that met a renewal holding the row got a 500.

**What we changed.**
- A failure is committed, then raised.
- Postgres enforces the limits. On the renewal pool the lock limit is 15 s
  and the statement limit 16 s; the driver's limit comes 1 s after that and
  only catches a silent server. Only a lost connection leads to renewing in
  memory.
- While Postgres is away, a failed fetch backs off inside the process.
- The token row stores the sign-in version. A row for another version counts
  as empty, and a copy with old settings may use the current token but never
  fetch.
- `forget()` stops a background renewal. A save that meets a renewal says
  "being renewed, save again" (`store.drop_token`, now also used when a server
  takes an existing sign-in).
- A revoked token still renews at once (entry 15), but at most 5 times a
  minute per sign-in in each process, so one bad server replica can't make
  every call fetch.
- An old token may stand in until it really expires while renewing fails, but
  never one the server just refused.
- Found on the way: migrations waited for other copies with a blocking
  `pg_advisory_lock`, which the 6 s driver limit would cut off, failing the
  pod's start. Now it tries the lock once a second, for up to 10 minutes.

**Tests.** `tests/integration/test_renewal.py` (7), 3 unit tests, and
`test_migration_waits_for_another_copy_longer_than_the_driver_limit`.

## 20. Independent reviews: security hardening

**What happened.**
- The sign-in Test fetched from any host and showed the reply (SSRF).
- Five wrong passwords locked the only admin out, for everyone.
- `::ffff:100.100.100.200` and the NAT64 forms of the metadata address got
  past the egress check. DNS was asked again between the check and the
  connection (rebinding).
- `/readyz` went unready after 5 minutes without Postgres, so a load balancer
  would drop every copy and apps would get a platform error instead of ours.
- One `PATCH` could move a fetched token to a new host without confirmation,
  and the background health check sent it there too.
- Smaller gaps: the Origin check ignored the scheme; the admin link was a
  structured log field; new keys could be cached; header settings accepted
  line breaks; token answers had no size limit; the samples' `/control` hooks
  were always on.

**What we changed.**
- Test goes through the allowed-hosts check.
- Wrong passwords slow down only the address they come from (waits double
  up to 5 minutes). The right password works from anywhere. Behind a proxy,
  set `FORWARDED_ALLOW_IPS` so uvicorn sees the real address.
- IPv4 hidden in IPv6 is checked too. `check_url` remembers the addresses it
  approved, and our transport connects to those, keeping the host name for
  `Host` and TLS.
- `/readyz` stays ready and reports `"stale": true`.
- A new address for a fetched token waits for *Confirm address*. Test, the
  server page and the background check all stop there.
- Origin must match the UI's scheme, host and port (`MCPGW_UI_URL` when the
  UI runs on the Vite dev server).
- `/api` bodies are limited to 1 MB. The CSP adds `base-uri` and
  `form-action`. `/api/docs` is off: its script came from a CDN that our own
  CSP blocked. `openapi.json` is served only in the local setup.
- Key responses are `no-store`. Header settings refuse control characters and
  connection headers (`TE`, `Upgrade`, `Proxy-*`, ...). Token answers are
  limited to 64 KB.
- Sample hooks need `SAMPLE_TEST_HOOKS=1` and a JSON body. Compose drops all
  capabilities, sets `no-new-privileges`, runs the samples read-only, and pins
  base images by their multi-arch digest.

**Tests.** 30 unit cases, 7 integration tests in `test_security.py`.

**Lesson for running tests side by side.** Two suites running at once shared
`test-results/<module>/keys`, and a restarted copy found "the encryption key
does not match this database". Give each run its own `MCPGW_TEST_LOGS`.

## 21. A demo you can open, a logo, screenshots

**Why.** The README should show what the gateway looks like, and anyone
should be able to see it working with one command.

**What we added.**
- `make demo`: the local setup, then `scripts/seed_demo.py` fills it through
  the same API and `/mcp` a person and an app would use. That means both
  samples tested, read-only tools approved, `delete_ticket` left for review,
  three apps, and real calls (some refused). The `demo-traffic` service
  (compose profile `demo`) keeps the apps calling at a rate that rises and
  falls, so the charts have a shape. No data is faked.
- `docs/images/logo.svg`: many servers through one gate to one app, in the
  UI's colours. `ui/scripts/render-brand.mjs` renders the PNGs and the GitHub
  social preview; `ui/scripts/screenshots.mjs` takes the README screenshots
  (pages that show a full key are left out).

**What failed on the way.**
- The logo's line from the gate to the app didn't render. A gradient with the
  default `objectBoundingBox` units on a perfectly horizontal line has a
  zero-height box, so it paints nothing. Fixed with `userSpaceOnUse`.
- Reading the screenshots turned up four UI faults, all fixed:
  - the sidebar still showed the old icon;
  - the overview said "1 tool definitions wait";
  - the server page didn't say a destructive tool "may delete data";
  - on Add a server, the Title field sat lower than Name, because the grid
    stretched both fields to the same height.
- The browser test looked for a "Use sample: Docs" button; compose titles
  that sample "Documentation". The test now accepts both.

## 22. A column added to the first migration broke an existing database

**Symptom.** `make e2e` failed with `column sign_in_token.sign_in_version does
not exist`. The unit and integration tests passed.

**Cause.** The renewal fix (entry 19) added the column by editing
`0001_initial_schema.py`. The tests create a fresh database each time, so they
ran the edited 0001. The E2E stack kept its database volume from an earlier
run, and that database was already at revision 0001, so Alembic saw nothing to
do and the column was never added. A real install upgrading to this version
would break the same way.

**Fix.** Put 0001 back and add `0002_token_sign_in_version.py`. It uses
`ADD COLUMN IF NOT EXISTS`, because databases made by the interim build
already have the column. New test:
`test_a_database_at_an_older_revision_is_brought_up_to_date` stops a database
at 0001, then runs the normal start-up migration.

**Rule.** Never edit a migration that has run anywhere. Add a new one.

## 23. Release 1.1: what Claude Code needs from a gateway

We connected Claude Code to the release 1 gateway and looked at what it
actually loads. Claude Code searches tool descriptions only when it needs a
tool; up front it reads tool names and each server's instructions, cut at
4,096 characters. Four things followed:

- **Instructions were two fixed sentences.** With ten servers behind one
  address, the model learned nothing about what was there. Each app now gets
  its own text: the safety sentence, then each server it may use with its
  title, the first line of its description and its tool count. A server is
  named only if the app can see at least one of its tools, and only admins
  write descriptions, so nothing a server sends reaches the text. Past the
  limit, descriptions shorten first, then the last servers become "and N more".
- **One address meant long names.** `mcp__gateway__tickets_get_ticket` for
  every tool. `/mcp/{server}` serves one server with short names. It can only
  narrow an app's rules: the address goes into an ASGI scope key that nothing
  a client sends can set, every call is still checked against the rules, and
  an unknown server looks exactly like a forbidden one.
- **The gateway advertised features it doesn't serve.** FastMCP's defaults
  announced prompts, resources with subscriptions, completions, logging and a
  UI extension. Clients asked for empty lists. A middleware now advertises
  tools only.
- **Rule changes never reached connected clients.** The list-change signal
  compared which tools existed, not what each app could see, so changing an
  app's rules sent nothing. `what_apps_see()` compares (app, tool, definition).

**Rule.** Test with the client people will use, not only with the SDK client.

## 24. A notice the older protocol could never receive

**Symptom.** After entry 23, clients on protocol 2025-11-25 were told
`tools.listChanged: true` but never got a notice.

**Cause.** The gateway runs without sessions (`stateless_http=True`). On the
older protocol notices travel on the GET stream, and a stateless server
answers that with 405. Only 2026-07-28 clients, which listen with
`subscriptions/listen`, can receive one.

**Fix.** Advertise `listChanged` on 2026-07-28 only. Older clients pick up
changes the next time they list. The capability test now checks the flag per
protocol era.

**Rule.** Don't advertise what you can't deliver; check it on a running copy.

## 25. The first result size limit let a zip bomb through

**Symptom.** An automated security review of the size limit pull request:
a server could send a small gzip body that unpacks past the limit.

**Cause.** The limit counted bytes as they arrived, but httpx unpacks
`Content-Encoding: gzip` after that point. 64 KB on the wire could become
64 MB in memory.

**Fix.** Answers with any `Content-Encoding` other than none or `identity`
are refused before reading (`bad_encoding`). The gateway already asks for
`identity`. A unit test sends a 64 MB bomb and checks that 0 bytes were read.
The cost: a server that gzips a 401 anyway gets `bad_encoding` instead of a
token renewal.

## 26. Compose killed a gateway copy in the middle of a call

**Symptom.** Testing the new drain locally: `podman compose stop` during a
slow call ended the copy with exit 137, and the call failed.

**Cause.** The copy drains for `MCPGW_DRAIN`, then gives running calls 35 s.
Compose waits 10 s by default before SIGKILL.

**Fix.** `stop_grace_period: 45s` on the gateway copies in
`compose.yaml`. Rerun: the call finished and the copy exited 0. The review in
entry 31 then noticed that 45 s only covers a drain of 0 s, the compose
default. With the production drain of 10 s, the kill would land before the
last call log rows are written, so it is 50 s now. Kubernetes
needs the same: `terminationGracePeriodSeconds` of drain + 35 s or more (ADR
section 19 says 60 s).

**Rule.** A drain is only as long as the slowest thing that can kill you.

## 27. "Connection closed" after a shutdown was the test client

**Symptom.** In the same test the FastMCP client reported "Connection closed"
after the slow call had returned its result.

**Cause.** The test script listed tools after the call, and that list went
to the copy that had just stopped. The call itself had succeeded. Clients
list first and then call, as Claude Code does.

**Fix.** None in the gateway. The test lists first now.

## 28. Reusing connections to servers

Every call opened a new connection to the server and resolved DNS again.
Connections are now pooled per server address, certificate authority and the
IPs the egress check approved. Each pool's transport connects only to that
host and those IPs, so DNS rebinding protection is unchanged. Approved DNS
answers are kept for 30 s and checked against the current rules on every
call. Each call still gets its own HTTP client and MCP session.

Measured with `scripts/bench_calls.py`:

| Case | Before | After |
|---|---|---|
| Local HTTP, 10 at a time | 375 calls/s | 407 calls/s (+8.5%) |
| Local TLS, 10 at a time | 369 calls/s | 437 calls/s (+18%) |
| TLS, 2 ms round trip, 1 at a time | p50 17.2 ms | p50 9.7 ms (−44%) |

The local plain HTTP gain is small because the round trip is near zero.

## 29. The slowest-5% figure read the whole call log

The Overview's p95 ran `percentile_cont` over the raw call log every 5
seconds. At the ADR's rates that is tens of millions of rows in 7 days, past
the 5-second statement limit. The call log writer now also counts each
minute's durations in fixed buckets (growing by 1.5× from 1 ms to 60 s,
migration 0003), and the p95 is estimated from them: within about a quarter
of the exact value and never above the slowest call. The stats endpoint also
filters by app and server now. Rows written before 0003 have no buckets and
are left out of the estimate.

## 30. UI review of the running demo

A review of the demo at 1440 and 390 px found:

- every confirm dialog opened in the top-left corner (Tailwind's reset removes
  the browser's centring for `<dialog>`);
- "Add a second key" created a key in one click; it now asks for a name and an
  expiry first. A name over 100 characters gave a 500 (the column is 100
  long); the API now answers 422;
- edits to rules and servers were lost without warning when leaving the page;
- tools waiting for review showed no description;
- "1 calls failed";
- at 390 px, 12 of 15 pages scrolled sideways. Below 1024 px there is now a
  top bar with a drawer, and grids drop to one or two columns. Desktop was
  pixel-compared before and after: under 0.4% per page, all live text.

## 31. Nine branches, one release candidate

Each part of 1.1 was built on its own branch with its own tests, by separate
agents in separate worktrees. They touched the same files (`server.py`,
`tool.py`, `upstream.py`, the connect settings), so we merged them all into
a local release candidate first, resolved the conflicts there, and tested
that: the full suite, `make e2e` and `make ui-e2e` on candidate images, a
script against the compose stack (instructions on both eras, capabilities,
`/mcp/tickets`, a 4 MB result refused, a list-change notice reaching the
other copy in 0.06 s), a SIGTERM during a slow call, and real Claude Code with
`--strict-mcp-config` through both addresses. Claude Code's debug log showed
it negotiates 2026-07-28 and opens a `subscriptions/listen` stream, so the
list-change notices of entry 23 do reach it.

A separate review of the combined change came last, by an agent that had seen
none of our reasoning. It found no security hole and no 500, and five real
problems, each fixed on its own branch with a test:

- **The list-change check was slow at scale.** Every reload (every 10 s, even
  with no change) compared what every app could see, twice. At the ADR's
  target size (200 apps, 2,000 tools) that blocked the event loop for 290 ms.
  Each snapshot is now worked out once, and each app is checked only against
  its rules' servers: 10 ms.
- **The encoding check was too eager.** It refused a call when any answer in
  it carried `Content-Encoding`, even one whose body was never read, ran
  before the 401 renewal, and refused encodings httpx doesn't unpack (a wrong
  `utf-8`). Now only gzip, deflate, br and zstd count, a gzipped 401 still
  renews, and only bytes that arrive are refused. A first version decided
  "empty" from `Content-Length: 0`; the automated security review pointed out
  that `Transfer-Encoding: chunked` overrides it, which would let a zip bomb
  through again. It now goes by the bytes received.
- **The p95 query exploded rows.** `unnest(buckets) … GROUP BY` made 29 rows
  of each stats row: 3.4 s for 7 days at 1.5 M rows. One pass summing each
  bucket takes 0.41 s.
- **Compose could kill a copy before its last call log rows** (entry 26):
  50 s now.
- **The Tools page showed a rejected definition as pending.** Only pending
  definitions are shown now.

Merging those fixes back went wrong once. A conflict in `compose.yaml` was
settled with `git checkout --theirs`, which takes the whole file, not the
conflicting lines, and quietly dropped the `${MCPGW_IMAGE}` names. `make e2e`
then built the candidate images and started the stack from older `:dev`
images, and every test passed. The hands-on script caught it: no
instructions, all capabilities, 404 on `/mcp/tickets`.

**Rule.** Branches that pass alone can still fail together. Test the merge,
and have someone who didn't write it read it. After settling a conflict,
diff the file against both sides. And check that the tests ran against what
you think they ran against.

## 32. Test right after Add could fail to get a token (found by CI)

**Symptom.** CI on the shutdown branch failed while setting up a test:
"Found 127.0.0.1", then "Couldn't get a token: the token URL is not allowed:
127.0.0.1 is not an allowed host". The same host, one step apart.

**Cause.** Two writers for one list. The health checker reads the allowed
hosts from the database and puts them in the token keeper. The snapshot
listener puts the snapshot's hosts there too. A snapshot read that started
before the server was saved finished after the checker and put back the old
list. It was on `main` all along; the new test just started a fresh copy at
the right moment.

**Fix.** The keeper asks the database before refusing a token URL. Only a
refusal costs a query. New test:
`test_a_host_allowed_after_the_last_snapshot_is_read_from_the_database`.

## 33. Company tokens for apps (release 2, PR C)

**What.** `/mcp` accepts a token from the company login as well as an app key
(`src/mcpgw/oidc.py`, `CallerVerifier` in `gateway/server.py`). Client IDs
belong to apps (`app_client`, migration 0005), refused clients show up under
Apps as *unknown apps*, rules can name groups, and the call log names people
with a keyed hash by default. Tested against a real Keycloak 26.8.3 in a
container (`tests/keycloak.py`), with two realms.

**FastMCP's `JWTVerifier` was not enough.** It accepts a token without `exp`
(the ADR requires one), has no leeway on `exp`, checks a single algorithm and
has no discovery. We check tokens with joserfc, which FastMCP already depends
on, so no new dependency. The claim rules are ours, never FastMCP's
`client_id`, which falls back to `sub`.

**A real service-account token had no `client_id` claim.** The Keycloak
docs say the realm's `service_account` scope adds `client_id` to
client-credentials tokens. In our imported realm, where the service-account
user is defined in the realm file (to put it into a group), the token had no
`client_id`, `clientHost` or roles at all. The `service-account-` user name
caught it. Without the real container, a person test built on the docs alone
would have read that token as a person who is in `/support-leads`.

**The first person tests failed open (found by a security review).** The
`generic` preset, which was also the default, called a token a person when
`sub` wasn't the client ID (RFC 9068 says it SHOULD be the client for client
credentials). But a Keycloak service account's `sub` is its user's UUID, and
an Entra app-only token's `sub` is the service principal's object ID, so a
client-credentials token would have counted as a person and matched group
rules. Fix: every preset needs a positive, documented sign of a person
(Keycloak: a login session `sid` and no service-account sign; Entra: `idtyp`
or `scp`; Okta: `uid`; Auth0: a `provider|id` user ID and no
client-credentials grant). `generic` has none unless
`MCPGW_OIDC_PERSON_CLAIM` names one, and warns at start. There is no default
preset: `MCPGW_OIDC_PRESET` is required with the issuer. The integration test
decodes a real client-credentials token from a service account that is in the
group and checks it is no person under both presets.

**Shared sample state.** The first full run failed seven tests in other
modules with "No ticket 2": the new test deleted ticket 2 on the sample
server that every module shares. It now deletes a ticket nobody has.

**Mutation checks.** Every new test was run against a deliberately broken
copy of the code it guards. Two checks were already done by joserfc (a
`crit` header, a key published for encryption), so our own copies of them
were removed; the tests stay as guards on the library.

## 34. A second `apply` would have thrown every token away

**Symptom.** Found while writing `mcpgw apply`: a pipeline that applies the
same files twice would fetch new tokens for every sign-in, each time.

**Cause.** Saving a sign-in drops its stored token on purpose (ADR section 8),
so "apply writes everything again" meant "renew everything again", and on
services with `new_token_cancels_old` it cancelled tokens other copies were
still using.

**Fix.** Apply compares each sign-in (type, settings, resolved secrets,
servers) and saves only the ones that differ.
`test_a_second_apply_changes_nothing_and_keeps_the_token` checks
`updated_at` and the change log.

**Rule.** An idempotent command must also be idempotent in its side effects,
not only in the rows it leaves behind.

## 35. The lockfile wasn't always the same text

**Symptom.** Mutation testing of `mcpgw export`: removing `sort_keys` didn't
fail the determinism test.

**Cause.** The test shuffled list order, never key order. Once it shuffled
keys too, a real bug showed: PyYAML writes `&id001` and `*id001` when two
values are one object in memory, so equal approvals could give different
files.

**Fix.** The dumper never writes aliases. The test shuffles keys and lists.

**Rule.** A test for "always the same output" must vary every input that may
vary, or it only tests the cases you thought of.

## 36. Files could approve their own tools (found by review)

**Symptom.** The independent review of release 2: a team's apply key could
set `on_change: accept` in a file, and the health check would then approve
every new tool on that team's servers.

**Cause.** `apply` copied `on_change` from the file like any other field. But
`on_change: accept` isn't configuration, it is an approval, and approving is
the one thing files must never do.

**Fix.** A file may not choose accept, except in the local setup. An admin
chooses it on the server's page; a file that leaves `on_change` out keeps that
choice. The security review of the fix added two more: the admin's accept
ends (back to review, with the reason in the change log) when a file or the
UI moves the server to another address or sign-in, or changes the sign-in's
type, settings or secret references. A rotated secret behind the same
reference is not a move.

**Rule.** For every field a file may set, ask whether it changes what a model
reads. If it does, it belongs to a person, not to a pipeline.

## 37. Apply could open the egress boundary (found by review)

**Symptom.** A security review of the files branch: any team with an apply key
could point a server at an internal address or the metadata service.

**Cause.** The first `apply` created an allowed host for every host the files
named, with the kind and plain-HTTP choice the file asked for. Allowed hosts
are the admin's boundary. The same review found that the "address already
registered" check compared raw strings, so `//mcp/` or a default port slipped
past it.

**Fix.** Apply adds a host by itself only if it is a DNS name (no address in
any form), public, HTTPS, and resolves to public addresses at that moment.
Anything else needs an admin to allow the host for that source first, and
`--prune` only takes the source off a host. Addresses are compared after
`egress.normalise_url()` (RFC 3986 dot segments, escapes of unreserved
characters, default ports), and a user name or password in an address is
refused. The cost: one admin step per internal host.

**Rule.** Automation may narrow a boundary on its own, never widen it.

## 38. The example workflow gave the apply key to unreviewed code (found by review)

**Symptom.** The first GitHub Actions example showed the plan on pull requests
with the same key that applies on `main`.

**Cause.** Pull requests from branches of the same repository get its secrets,
so code nobody had reviewed could read a key that changes production. A later
review found a second gap: the workflow ran `mcpgw` with `uvx` from Git,
without the lockfile, while holding that key.

**Fix.** Admin keys have a `plan` permission that the gateway allows only for
dry runs (403 otherwise). The pull-request job holds a plan key; the apply key
is a secret of a `production` environment limited to `main`, read only by the
job that runs on pushes there. The workflow checks that `MCPGW_REF` is a full
commit, installs from `uv.lock` without the key, and gives the key only to the
step that runs `mcpgw`. A unit test checks these properties in the example.

**Rule.** An example is the code people copy. Review it like production code.

## 39. Removing an unused tool dropped a rule's groups (found by review)

**Symptom.** The review: in the context budget, "Remove" on a tool turned a
rule for some groups into a rule for everyone.

**Cause.** The panel rebuilt each changed rule as `{server, tools}`. Behind it,
the budget's "what does an all-approved rule cover" was the union of the app's
rules for everyone, so a group rule turned into the wrong list. The
integration test's helper had copied the same shape, so it agreed with the
bug.

**Fix.** `{ ...rule, tools: left }` keeps every other field, and an
all-approved rule covers every approved tool on that server. Group rules
count in the budget as if the person were in every group, so the figures are
for the longest list anyone using the app gets.

**Rule.** Code that rewrites a record changes one field and copies the rest.
A test helper that rebuilds data the same way as the code proves nothing.

## 40. A 1.1 copy would have taken a viewer for the admin (found by review)

**Symptom.** The review, thinking about a rolling upgrade or a rollback: a
company viewer's console cookie, sent to a 1.1 copy, would be the admin's.

**Cause.** 1.1 has one user, so its `session_user` took any session row with
`id_hash = sha256(cookie)` as the admin. Release 2 writes rows for viewers to
the same table. The same review found that a 1.1 copy shows a group rule as a
rule for everyone, and saves it that way.

**Fix.** Release 2 stores sessions under `HMAC-SHA256("mcpgw ui session v2",
cookie)`, so 1.1 finds nothing and shows the login page. Release 2 still looks
up the plain SHA-256 too, so sessions 1.1 made (always the local admin)
survive the upgrade. A new hash label instead of a new cookie name kept the
change inside `identity.py`. The rules problem can't be fixed in 1.1, so
[docs/upgrading.md](upgrading.md) says to finish the rollout before using
groups and never to edit rules on a 1.1 copy. A real rolling upgrade on one
database checked both.

**Rule.** Every new row in an old table will be read by old code during a
rollout. Ask what the old code makes of it.

## 41. Any `v*` tag could publish a signed image (found by review)

**Symptom.** The review: a `v*` tag on any commit, even an unmerged branch,
ran the publish job and got a signature that matched the README's verify
command.

**Cause.** For a tag push GitHub runs the workflow file from the tagged
commit, and nothing checked where that commit came from. A manual republish
from `main` had a second problem: it built `refs/tags/vX` but signed as
`refs/heads/main`.

**Fix.** The publish job fails unless the tagged commit is on main
(`git merge-base --is-ancestor`), the manual republish is gone, and the verify
regex accepts only a strict version tag. Because a changed workflow file can
drop any check in it, the real control is repository settings, listed in
CONTRIBUTING "Releasing": tag rulesets (only admins create `v*` tags, nobody
moves or deletes them) and a `release` environment limited to `v*` tags with
required reviewers.

**Rule.** A check inside the workflow it protects stops mistakes, not attacks.
Put the control where the attacker can't edit it.

## 42. The proxy trusted names it hadn't checked, and a DNS cache crossed paths

**Symptom.** Two security follow-ups on the company proxy: a public name that
resolves to an internal address was sent to the proxy, and after a proxied
call, a direct call to the same host could read an empty cached answer.

**Cause.** Behind a proxy the gateway can't pin addresses, so the first
version skipped its own DNS check for proxied hosts. And proxied lookups,
which may fairly come back empty (the proxy may be the only resolver), went
into the same cache as direct ones, where an empty answer meant "no
addresses to restrict".

**Fix.** Proxied names are checked with our own DNS too, and refused if they
resolve to private, loopback, link-local or metadata addresses. They have
their own cache (`_PROXIED_DNS`), and an empty pin on the direct path is a
refusal. The proxy test first passed for the wrong reason, because it relied
on traffic from other tests; it now adds its own internal server.

**Rule.** "Nothing to check" and "nothing allowed" must never share a value.

## 43. A webhook could be sent twice, or retried forever (found by review)

**Symptom.** Three review findings on notifications, all about copies and
time.

**Cause.**
- A send had a 10 s timeout per read, not per request. A receiver dripping a
  header byte every 3 s held the request past the 60 s lease, and another
  copy sent the message again.
- A row whose channel couldn't be decrypted or whose message couldn't be
  decoded failed outside the `try`, so it was claimed and retried forever.
- Repeat suppression read and wrote without a lock, and used the app's clock.

**Fix.** Each send runs under `asyncio.timeout(15)`, up to 10 at once, while
claiming goes on. An unreadable row fails once with a clear error, unknown
message fields are ignored (copies of two versions share the outbox), and
`claim` gives up on rows at the attempt limit. Queuing takes a per-channel,
per-subject advisory lock and the database's `now()`. Earlier, the
expiring-key scan had alerted twice when two copies ran it at once; it took
an advisory lock for the same reason. The drip receiver in the test first
reported two open requests at once, because it only noticed the hang-up on
its next write; it now polls the socket.

**Rule.** A lease is only safe if every step inside it has a deadline shorter
than the lease.

## 44. Two pipelines at once

**Symptom.** Reviews of `apply` and `propose`: concurrent applies of two
sources gave a 500, and `propose` could grow the approval queue without
limit.

**Cause.** The per-source lock didn't cover shared rows (a host's sources,
global names). The first fix, one global lock, let one slow file (DNS for
many hosts) block every team, plans included. The pending count in `propose`
was read without a lock, so two proposals could each pass a cap.

**Fix.** DNS checks run before the lock, dry runs take none, the lock is
tried for 10 s and then gives a 409, and a leftover `IntegrityError` is a 409
too. `propose` locks the server row and refuses past 500 waiting definitions.
Without the row lock, two proposals of 300 sent at once were both kept in
3 of 3 runs. A gotcha on the way: `session.rollback()` expires ORM objects, so
reading `server.name` afterwards for the error message raised `MissingGreenlet`
and a 500; the message uses the name from the request.

**Rule.** Do slow work before taking a lock, and have the lock give up with a
clear answer.

## 45. A wrong database address printed its password

**Symptom.** Review finding: `MCPGW_DATABASE_URL=mysql://user:secret@db/x`
(a wrong scheme) printed the whole address in the start-up error.

**Cause.** The settings explainer appended `found '<input>'` to every error.

**Fix.** The first fix redacted `user:pass@` with a regex. A security review
showed that a password with `/`, `?`, `#`, `@` or a quote slipped past it.
Now settings errors never echo the value of a setting named like an address
or a secret, nor any value containing `://` or `@`; the scheme check prints
only a validated scheme. The rule covers `MCPGW_PROXY`, `MCPGW_TRACE_LINK`,
the metrics token and the console client secret too.

**Rule.** Don't redact secrets with patterns. Don't print them.

## 46. A refused client certificate looked like a dropped connection

**Symptom.** A server that refused the gateway's client certificate showed as
"connection closed", with an empty `ReadError`, not as a sign-in problem.

**Cause.** In TLS 1.3 the server checks the client certificate after the
handshake, so the client learns about it on its first read, as a closed
connection.

**Fix.** `upstream.diagnose_certificate` turns that case into a sign-in
error with a clear message. Separately, Python 3.13 refused the test
certificates (missing authority key identifier); `tests/certs.py` now adds
the authority and subject key identifiers.

**Rule.** Test the failure path against a real server; the error you get is
often not the one the protocol describes.

## 47. FastAPI's own telemetry skipped the allowlist

**Symptom.** Building traces: spans and metrics appeared that our exporter
never saw.

**Cause.** FastAPI 0.168 has built-in OpenTelemetry: per-route metrics, spans,
exception logs, and exporters it configures itself from the `OTEL_` variables.
Those would have sent exception messages and request details past the field
allowlist.

**Fix.** `FastAPI(telemetry=...)` turns them off, and a metrics view keeps
only `mcpgw_` meters. An `UpDownCounter` has no series until its first
`add()`, so ours start with `add(0)`. Tracing costs about 1 to 2 ms at p50.

**Rule.** An allowlist must cover every library that can see the global
provider, not only your own code.

## 48. Testing a company login without a browser

**Symptom.** The browser-less login flow (httpx posting Keycloak's own login
form) failed on the second request with "Restart login cookie not found".

**Cause.** Keycloak marks its cookies `Secure` even on plain HTTP. Browsers
send them to `127.0.0.1` (a trustworthy origin); Python's cookie jar never
does. Also, a cookie set for `localhost` in an httpx jar isn't sent, because
`http.cookiejar` treats a dotless domain specially.

**Fix.** The test helper (`tests/keycloak.py`) sends Keycloak's cookies
explicitly, as a browser would, and the replay test sends its copied cookie as
a header. Real Chrome needed nothing, and the browser test also proved the
flow cookie must be `SameSite=Lax`: a mutation that made it `Strict` broke the
redirect back from Keycloak.

**Rule.** When a test client differs from a browser, keep one real browser
test to show the difference is only in the client.

## 49. The route walk found no routes

**Symptom.** The new test that checks every admin route for a role check
passed, then its own guard ("the walk finds the whole API") failed.

**Cause.** FastAPI 0.168 includes routers lazily: `app.routes` holds
`_IncludedRouter` objects, not the routes in them.

**Fix.** `fastapi.routing.iter_route_contexts(app.routes)`. The test now
proves that the routes taking an admin key are exactly the four pipeline
routes, every change needs `current_editor`, and every read a login, with no
exceptions added later.

**Rule.** A test that walks a collection must also check that it walked all
of it.

## 50. Saving an app's rules reverted on the second Save

**Symptom.** In the console, saving an app's rules twice showed "Unsaved
changes" again and restored the old rules. The component tests passed.

**Cause.** The editor reset before the refetch finished and re-read the stale
rules. In jsdom the fake backend answered before React's next render, so the
tests never saw the gap a network has.

**Fix.** Wait for the app and budget queries to refresh, then reset. The fake
backend now answers the refetch 50 ms later, and the test fails without the
fix. The bug was older than release 2.

**Rule.** A fake that is faster than anything real hides every ordering bug.

## 51. A disabled button can't explain itself

**Symptom.** Viewers saw dimmed buttons, but no "Viewers can't change this"
tooltip.

**Cause.** Browsers fire no hover events on disabled buttons, and the design
system's `disabled:pointer-events-none` made sure of it.

**Fix.** Locked controls use `aria-disabled`, swallow the click, and become
`type="button"` so they can't submit their form. Small edit forms with one
field are hidden for viewers, because pressing Enter submits a one-field form
even without a submit button.

**Rule.** "Disabled" removes the explanation along with the action. Lock the
action, keep the explanation.

## 52. Glass never blurred in the built console

**Symptom.** Dialogs were hard to read in the light theme: the page showed
through their text. In the dev server they looked fine.

**Cause.** Two at once. Lightning CSS (run through Tailwind), given both the
standard and the `-webkit-` `backdrop-filter`, kept only the prefixed one, so
since release 1 the production CSS never blurred in Chrome or Firefox. And
entrance animations used `animation-fill-mode: both`, so a finished animation
kept its opacity and transform, which made the panel a backdrop root with
nothing behind it to blur.

**Fix.** Only the standard property, a nearly solid `--overlay` surface with
a 28 px blur for dialogs, the drawer, toasts and tooltips, a blurred scrim, and
entrance animations that fill `backwards` only. A browser test against the
built image now checks that dialogs are solid and blurred in both themes.

**Rule.** Check the built output, not the dev server.

## 53. Try it found two old bugs in the call path

**Symptom.** Running tools from Try it through the real call path: the
rate-limit test's first run came back `limited`, and cancelling a run was
logged `ok`.

**Cause.** `Limits.take` read the clock before making a new bucket, so a new
bucket started a hair below full: an app allowed 1 call a minute had its
first call refused. And an app hanging up mid-call was logged `ok`, because
cancellation wasn't caught. Finding the hang-up was a third problem:
`request.is_disconnected()` never saw it through Starlette's
`BaseHTTPMiddleware`, so a cancelled 8 s call ran for 8 s.

**Fix.** The bucket starts full, `GatewayTool.run` logs `cancelled`, and the
endpoint waits on `request.receive()` for `http.disconnect`.

**Rule.** A second caller of old code is a free review of it.

## 54. The budget read a busy app's whole call log

**Symptom.** After Try it runs stopped counting as use in the context budget,
each budget page read every call of the app in the window.

**Cause.** The per-minute counts have no `via` column, so the fix counted from
`call_log` with `via IS DISTINCT FROM 'try_it'`.

**Fix.** Sum the per-minute counts again and subtract Try it runs per tool,
found through a partial index `WHERE via = 'try_it'`. The query keeps
`'try_it'` as a literal, because a bound parameter can't match the index
predicate in a generic plan; an `EXPLAIN` check on 20,000 rows guards it.

**Rule.** A correctness fix on a hot path needs a look at its query plan.

## 55. Thirteen branches, one release candidate

Release 2 was thirteen pull requests by separate agents in separate
worktrees, several stacked on each other. As in entry 31, they were merged
into release candidates and tested together: 702 Python tests, 173 UI tests,
the compose and kind end-to-end suites, 15 browser tests, the monitoring
stack, real Claude Code, files through `mcpgw apply`, and a rolling upgrade
from 1.1 on one database. The merge found what no branch could:

- **Migration numbers.** Several branches each added "the next" migration.
  They were renumbered 0004 to 0008 with one Alembic head; whichever merges second
  re-points `down_revision`.
- **A broken import.** One branch's new routes used the `Admin` dependency
  that another branch had replaced with `Viewer` and `Editor`. Merged as is,
  the module failed to import. The route walk (entry 49) also checks the role.
- **A test that needs compose ran on kind.** The metrics-token test reads a
  file with `compose exec`; the kind job runs the same suite. It is marked
  `@compose_only`.
- **A stale document.** One branch's deploy guide said port 8080 was open to
  anyone, after another branch had restricted the NetworkPolicy.
- **Generated types drifted.** `ui/src/api/schema.d.ts` had been stale since
  1.1, because the generator crashed with TypeScript 7 and nobody noticed.
  It now runs from `ui/tools` with its own lockfile (an unlocked `npx --yes`
  was refused in review), and CI fails when the file doesn't match the API
  (`make api-types`). Then a docstring change on a lower stacked PR failed a
  higher one's check: endpoint docstrings are API text.

**Rule.** Same as entry 31, and one more: anything generated from the code
needs a check in CI, or it silently stops being generated.

## 56. Tests that passed for the wrong reason

Mutation testing (break the code, see a test fail, restore it) ran on every
release 2 branch. Besides real bugs (entries 35 and 39), it found tests that
couldn't fail:

- `assert httpx.get(...)` asserts the response object, which is always true,
  not its status.
- A mutation of "a secret is logged" passed because its indentation didn't
  match, so nothing changed. Check the mutation applied before trusting a
  green run.
- An egress test cached a DNS answer for one case that the next case read, so
  mutants were caught or missed by accident. The tests now reset the cache.
- The export test never had a pending definition in the database, so
  dropping the "approved only" filter passed.

**Rule.** A test you have never seen fail is a guess.

## 57. An SBOM too big to sign

**Symptom.** Publishing v2.0.0 failed at "Attach an SPDX SBOM" with a 502 from
Sigstore's log (`rekor.sigstore.dev`), after the images were pushed and signed.
It looked like an outage, so the job was run again. It failed at the same step.

**Cause.** Most likely their size. The same SBOMs failed both times: the
gateway's for arm64 and the samples' for amd64, while the gateway's for amd64
worked both times, and so did all the signatures, which are small. syft lists
every file in the image (21,877) as well as its 567 packages, so each SBOM is
over 18 MB. The upload that worked was 25,161,415 bytes, 4 KB under 24 MiB, and
the arm64 one is above that. Not explained: the samples' SBOM should be almost
the same size as the one that worked. We found no page that states a limit.
Nothing made an SBOM before the first tag, so nothing showed it.

**Fix.** [.github/sbom.sh](../.github/sbom.sh) drops the file entries and keeps
every package (1.7 MB). The build job makes the SBOM on every pull request and
fails above 10 MB. A tag runs the workflow file from its own commit and can't be
moved, so v2.0.0 couldn't be repaired and needed a new version.

**Rule.** Before calling a failure an outage, compare what failed with what
worked. And run every step of a release that can run without the tag on pull
requests.

## Where the test suite stands

`uv run pytest tests/unit tests/integration`: 702 tests on the release 2
candidate, against a real Postgres 18 container, the three sample servers and two gateway
copies in separate processes. Each of the seven rules in ADR section 22 has its
own test (`tests/integration/test_invariants.py`, rule 4 in
`test_resilience.py`), plus the token lock (16 renewals in two pools → 1 fetch),
401 renew-and-retry, the token service going down, timeouts that are never
retried, rate limits, switching off within seconds, a server going down and
coming back, Host/Origin/CSRF checks, redirects not followed, allowed hosts,
secrets tied to addresses, and the schema check. Release 1.1 added
instructions per app on both eras, `/mcp/{server}` narrowing, capabilities per
era, list-change notices across copies, result size and encoding limits,
SIGTERM during a slow call and a listening client (real processes),
connection pools against real sockets and TLS, and p95 buckets.
Release 2 adds a real Keycloak container (`tests/keycloak.py`, two realms,
removed with its volume even when a test fails) for company tokens on `/mcp`,
groups in rules and company login for the console (entries 33 and 48), with a
browser test in real Chrome; a walk over every admin route for its role check
(entry 49); files and `mcpgw apply` from an empty database; notifications
with two control copies and a test webhook receiver; client certificates,
`private_key_jwt`, token files and a forward proxy against real servers;
metrics and traces against a small OTLP receiver; Try it runs through the
real call path; and Activity paging. Every new test was mutation-checked
(entry 56).

`make e2e`: builds both images, starts the compose stack (Postgres, two gateway
copies, three samples) and runs `tests/e2e`: the section 5 path through both
copies, token renewal across copies, the read-only non-root image, the
`admin-link` command, the metrics token, and that the stack runs the images
just built (entry 31). CI runs the same suite on kind with the dev overlay,
through port-forwards, after checking every overlay with `kubeconform`.

The reviews in entries 18 to 20 added the call-path, admin API, renewal and
security tests: asks from servers screened on both protocol eras, `_meta`
filtering, masking inside embedded resources, a second revocation within a
minute, migrations waiting for another copy, and an upgrade from an older
revision.

`make ui-e2e`: builds the image, starts its own stack on separate ports and
drives the real UI in Chrome with Playwright (15 tests: the first ten minutes
from sample to connected app, including a Try it run, every page in both
themes, keyboard and focus, the approval word diff and hidden characters,
reduced motion, the docs sample's fixed API key header, every page at 390 and
768 px with the drawer, tables as cards on phones, and solid, blurred
dialogs). `cd ui && npx vitest run`: 173 component tests (jsdom and Testing
Library).

Last full run, on the release 2 candidate (19 December 2026): 702 passed,
`make e2e` 8 passed, `make ui-e2e` 15 passed, vitest 173 passed, ruff and tsc
clean, the API types check clean.
