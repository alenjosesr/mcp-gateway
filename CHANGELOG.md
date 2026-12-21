# Changelog

What changed in each release. The design behind each one is in
[ADR 0001](docs/adr/0001-mcp-gateway-and-registry.md), section 23, and what
went wrong while building it is in the [build log](docs/build-log.md).

## 2.1.0 (2026-12-21)

Upgrading from 2.0.1: read [docs/upgrading.md](docs/upgrading.md) first. One
change below alters what token services receive.

### Behaviour changes

- **`service_token` asks for a token for the server, not for the gateway
  ([#63](https://github.com/alenjosesr/mcp-gateway/issues/63)).** The
  `resource` field (RFC 8707) of a token request was the gateway's own `/mcp`
  address (`MCPGW_AUDIENCE`). It now names the server the token is for, by its
  canonical address, as the MCP authorization specification asks; a sign-in
  that serves several servers sends one `resource` per server. A token
  service that checks `resource` may now issue tokens with another audience,
  or refuse a value it doesn't know: see
  [docs/upgrading.md](docs/upgrading.md) for what to check. To keep the old
  value, set `extra_fields: {resource: <the old value>}` on the sign-in.

### Fixes

- **Health checks keep `mcpgw propose` proposals.** When a tool's live
  version was still waiting for review, the next tools check deleted the
  proposal for it. ([#39](https://github.com/alenjosesr/mcp-gateway/issues/39))
- **Broken drafts no longer hide an outage.** Failing draft servers counted
  towards "most servers fail together", so a real outage wasn't marked down
  and a false alert went out. ([#40](https://github.com/alenjosesr/mcp-gateway/issues/40))
- **No deadlocks between copies writing call stats.** Each copy now updates
  the per-minute rows in the same order. ([#41](https://github.com/alenjosesr/mcp-gateway/issues/41))
- **Activity rows lost in a database outage are counted.**
  `mcpgw.call_log.dropped` now includes rows that no longer fit after a
  failed write. ([#48](https://github.com/alenjosesr/mcp-gateway/issues/48))
- **Made-up tool names don't fill the stats table.** Calls to unknown tools
  are counted under an empty tool name, as in the metrics; the call log
  still has the name. ([#49](https://github.com/alenjosesr/mcp-gateway/issues/49))
- **Rules for groups count in "who can call" and Try it.** The Tools page
  listed no app for a tool that only people in some groups get, and Try it
  said no rule gave it. The Tools page now counts such apps, as the context
  budget does, and Try it says "Only people in groups oncall, support get …"
  ([#44](https://github.com/alenjosesr/mcp-gateway/issues/44)).
- **The sidebar's approvals badge asks for a count.** Every console tab
  downloaded the whole approvals list every 5 seconds for it, which cost the
  database a few queries per waiting tool. It now reads the new
  `GET /api/approvals/count`
  ([#45](https://github.com/alenjosesr/mcp-gateway/issues/45)).
- **A failed refresh no longer throws away an open dialog.** When a page's
  background refresh failed (a short database failover, say), the server,
  app and settings pages turned into an error page and lost an open edit
  dialog with what was typed in it, a new secret included. The error page is
  now only for a first load that failed; a failed refresh shows a line above
  the content and keeps the page
  ([#46](https://github.com/alenjosesr/mcp-gateway/issues/46)).
- **A server's History no longer empties itself.** It read the newest 200
  changes of the whole installation and kept this server's, so once 200
  changes happened elsewhere it said "No changes recorded". It now asks for
  this server's changes only (`GET /api/activity/changes?server=`), and only
  while the panel is open instead of every 5 seconds
  ([#47](https://github.com/alenjosesr/mcp-gateway/issues/47)).
- **"See it in Activity" finds the call without scanning the call log.** Try
  it's link carried only the call's ID, which no index starts with, so with a
  big call log the lookup read every partition and could time out, every
  5 seconds. A run's answer now includes the call's time (`ts`), the link
  passes it, and `GET /api/activity/calls?call=…&ts=…` is a primary-key
  lookup. Links with only the ID search the last 24 hours
  ([#50](https://github.com/alenjosesr/mcp-gateway/issues/50)).
- **Viewers no longer get a "Continue setup" link that ends in a 403.** The
  server list showed it on draft rows to viewers too, and the setup page then
  ran a server test they may not run. The link is now for admins only, as
  the row menu already was; a viewer who opens the page gets no automatic
  test, and "Test again" is locked for them
  ([#51](https://github.com/alenjosesr/mcp-gateway/issues/51)).
- **A slow company login no longer holds up every company-token call
  ([#43](https://github.com/alenjosesr/mcp-gateway/issues/43)).** When the
  login's keys were due for their hourly refresh and the login was slow or
  away, every call with a company token waited for the one request that was
  fetching them, up to 20 seconds. Now only that request waits; the others
  check tokens with the keys already held. The rate limit on fetches is
  unchanged.
- **The README's steps for changing the encryption key are safe with several
  copies ([#64](https://github.com/alenjosesr/mcp-gateway/issues/64)).** They
  put the new key first in one step, so a copy not yet restarted couldn't read
  what restarted copies wrote. They now follow the order in the ADR and the
  backup guide: add the key at the end, restart, move it to the top, restart,
  `mcpgw rotate-key`, then remove the old key.
- **TLS options in `MCPGW_DATABASE_URL` work
  ([#65](https://github.com/alenjosesr/mcp-gateway/issues/65)).**
  `?sslmode=verify-full&sslrootcert=…` stopped the gateway's main connection
  pools from connecting, and `?ssl=require` stopped the `LISTEN` connection, so
  only `PGSSLMODE` and `PGSSLROOTCERT` worked. Now `sslmode`, `sslrootcert`,
  `sslcert`, `sslkey` and libpq's other TLS options in the address apply to
  every connection, with the same rules as libpq; `?ssl=<mode>` counts as
  `sslmode`.

## 2.0.1 (2026-12-19)

### Fixes

- **The images have their SBOM and build provenance.** Publishing 2.0.0 stopped
  part way: its images are signed, but most have no SBOM and none has build
  provenance, so two of the three checks in the README fail for them.
  Sigstore's public log refused most of the SBOMs, which were over 18 MB. They
  now list every package but not every file (1.7 MB), and each pull request
  checks their size. The gateway itself is the
  same as in 2.0.0.

## 2.0.0 (2026-12-19)

Release 2, "Team": the first release meant for a company. Upgrading from 1.1
needs a few steps in order: [docs/upgrading.md](docs/upgrading.md).

### Highlights

- **Company login for apps.** Apps may call `/mcp` with a token from your
  company login (Keycloak, Entra ID, Okta, Auth0 or any OIDC login) instead
  of an app key. Client IDs belong to apps; unknown ones show up on the Apps
  page with a one-click add. Presets fail closed: a token counts as a person
  only on a positive, documented sign.
- **Rules for groups.** A rule can be "only for people in these groups".
  Older copies leave such rules out instead of giving the tool to everyone.
- **Company login for the console, with roles.** Admins and viewers by group
  (`MCPGW_ADMIN_GROUPS`, `MCPGW_VIEWER_GROUPS`); everyone else gets no
  access. Viewers see every page and change nothing. The local admin stays,
  as the way in when the login is down.
- **Configuration in Git.** Servers, sign-ins, apps and rules from YAML files
  with `mcpgw apply` (plan, prune, one transaction, idempotent), admin keys
  per source with `plan`, `apply` and `propose` permissions, secret
  references, and an example GitHub Actions workflow with a plan key for pull
  requests and an apply key only on `main`.
- **Approving before a release.** `mcpgw propose` sends the next version's
  tools for review before the rollout and warns when a new input schema may
  refuse old inputs; `mcpgw export` writes a lockfile of the approved
  definitions, the same text every time.
- **Context budget per app.** How many tools an app is served, about how many
  tokens they take, which ones it never calls, and one click to remove them.
- **Running tools from Try it.** An admin can run a tool as an app, through
  the same call path as the app's own calls, after confirming. Logged as the
  admin.
- **Notifications.** Slack or signed webhooks hear about tools waiting for
  review, servers down or unable to sign in, refused sign-ins, and expiring
  app keys. Sent from an outbox written with the event, retried, never
  flooding.
- **More sign-ins.** Token files from the platform (such as Kubernetes
  service account tokens), client certificates (mTLS), `private_key_jwt`,
  and a company proxy for public hosts (`MCPGW_PROXY`).
- **Monitoring.** Prometheus metrics on `/metrics` behind a bearer token,
  OpenTelemetry traces with a fixed list of fields, trace links in Activity,
  a Grafana dashboard and five alert rules.
- **Kubernetes and OpenShift.** Plain Kustomize: autoscaled gateway,
  control, migrations in an init container, a 60 s grace period, restricted
  pods and NetworkPolicies. Tested on kind in CI.
- **Signed multi-arch images.** `linux/amd64` and `linux/arm64`, signed with
  cosign (keyless), with an SPDX SBOM per architecture and SLSA provenance,
  published only from a version tag on a commit on main.
- **Console.** Traffic panels on server and app pages, phone cards for
  tables, Activity in pages, readable dialogs in both themes, and a
  `rejected` state for tools nobody needs to review.

### Breaking and behaviour changes

- **Activity's calls API pages.** `GET /api/activity/calls` returns
  `{items, next}` instead of a list: 50 calls by default, at most 200, and
  `next` is the cursor for older calls (a bad cursor gives 400). It is the
  console's own API, but scripts that read it must change.
- **`/metrics` is off unless a token is set.** It answers 404 without
  `MCPGW_METRICS_TOKEN` (or `MCPGW_METRICS_TOKEN_FILE`, at least 16
  characters) and 401 without the right bearer token.
- **NetworkPolicy ingress is restricted.** With the manifests in `deploy/`,
  gateway and control accept connections only from their own namespace and
  namespaces labelled `mcp-gateway/client=true`. Label your ingress
  controller's and Prometheus's namespaces.
- **`on_change: accept` is refused in files.** A server from a file is always
  reviewed (outside the local setup); an admin can choose accept for a test
  server on its page.
- **`MCPGW_OIDC_PRESET` is required with `MCPGW_OIDC_ISSUER`.** There is no
  default, because a wrong guess could read an app's token as a person's.
- **`MCPGW_ADMIN_GROUPS` is required with `MCPGW_UI_OIDC_CLIENT_ID`.**
- **Settings errors never print values** of settings that hold an address or
  a secret, nor any value containing `://` or `@`.
- **During a rolling upgrade**, don't edit app rules or sign-ins on a 1.1
  copy, and expect to log in again when a request lands on one
  ([docs/upgrading.md](docs/upgrading.md)).

### Security fixes

Found by an independent review of release 2 before release, each fixed with a
test:

- Files could approve their own tools: `mcpgw apply` copied
  `on_change: accept` from a file, so a team's apply key could auto-approve
  its servers' new tools. Now refused, and an admin's choice ends when the
  server's address or sign-in changes.
- Removing an unused tool in the context budget turned a group-only rule into
  a rule for everyone. Rules now keep their groups, and the budget counts
  group rules.
- During a rolling upgrade or rollback, a 1.1 copy would have taken a company
  viewer's console session as the admin. Sessions are now stored so 1.1 can't
  find them.
- Any `v*` tag, even on an unmerged branch, could publish a signed image.
  Publishing now requires the tagged commit to be on main, manual republish
  is gone, and CONTRIBUTING lists the required tag rulesets and `release`
  environment.
- The company proxy trusted names it hadn't checked, and a cached empty DNS
  answer could then affect direct connections. The gateway now checks every
  proxied name with its own DNS, keeps a separate cache for the proxy path,
  and refuses an empty answer.
- Webhook sends had no overall deadline, so a slow receiver could make a
  message go out twice; an unreadable outbox row was retried forever; repeat
  suppression raced between copies. Webhooks can now be signed.
- Concurrent applies could race on shared rows; `propose` could grow the
  approval queue without limit; the address-already-registered check
  compared raw strings; the CLI would send an admin key over plain HTTP.
- The example workflow ran `mcpgw` without the lockfile while holding the
  apply key.

Also fixed in code that 1.1 shipped:

- A wrong `MCPGW_DATABASE_URL` printed the whole address, password included.
- GCP's IPv6 metadata address (`fd20:ce::254`) is now always blocked, like
  `169.254.169.254` and `100.100.100.200`.

### Other fixes

- An app limited to 1 call a minute had its first call refused.
- An app hanging up mid-call was logged `ok`; it is now `cancelled`.
- Saving an app's rules a second time could revert them.
- Glass surfaces never blurred in the built console (the production CSS kept
  only the `-webkit-` property).
- A tool whose definitions were all rejected said "waiting for review".

### Code audit of 2026-12-19

A second read-through of release 2 found 27 problems
([write-up](docs/audits/2026-12-19.md)). The six that had to be fixed before
release, and one more security fix, are in, each with a test:

- Security: many login attempts sent at once all got a guess before the wait
  started, and the password check stalled other requests
  ([#33](https://github.com/alenjosesr/mcp-gateway/issues/33)).
- Security: a server's progress text, and its questions on older protocols,
  reached the app unmasked. Progress now goes on as numbers only, and a
  question that contains the call's credential anywhere is not passed on
  ([#38](https://github.com/alenjosesr/mcp-gateway/issues/38)).
- Security: an unexpected failure inside the gateway was logged as `ok`, and
  its raw text, which could hold SQL, went to the app. It now has its own
  result, `error`, which counts as an error in Activity, the alert and the
  dashboard, and the app only reads that the call failed
  ([#42](https://github.com/alenjosesr/mcp-gateway/issues/42)).
- An expiry from a token service without a time zone, or in a format like
  `"3600s"`, broke calls or skipped the backoff
  ([#34](https://github.com/alenjosesr/mcp-gateway/issues/34)).
- Client certificates (mTLS) failed on Kubernetes, OpenShift and Docker,
  which had no writable `/tmp`
  ([#35](https://github.com/alenjosesr/mcp-gateway/issues/35)).
- A server copy that failed the egress check failed the call instead of
  trying the next copy ([#36](https://github.com/alenjosesr/mcp-gateway/issues/36)).
- After control was down for over a week, it could not start again; call-log
  partitions are now made one day at a time, and housekeeping failures are
  warnings ([#37](https://github.com/alenjosesr/mcp-gateway/issues/37)).

The other 20 are open issues, tracked in
[#60](https://github.com/alenjosesr/mcp-gateway/issues/60).

### Deferred

- Self-service access requests: release 3.
- Fetching the company login's keys through `MCPGW_PROXY`, or with a custom
  certificate authority.
- Multi-tenant Entra ID (one issuer is accepted).
- Answering a tool's mid-call questions (elicitation) from Try it.
- A "server owner" role that edits and approves one server's tools.
- Taking over entries made in the UI into files in Git.
- App keys and company-token client IDs from files.

## 1.1

What we learned connecting Claude Code to release 1: per-app server
instructions, one address per server (`/mcp/{server}`, narrowing only),
capabilities that match what the gateway serves, list-change notices when an
app's rules change, a 1 MB result size limit, draining on SIGTERM, reused
connections to servers, p95 latency per app and server, `.mcp.json` without
the key, and a layout for phones and tablets.

## 1.0

Release 1, "Core": the registry and gateway with the admin UI and a local
admin, app keys, sign-ins (`none`, `fixed`, `basic`, `service_token` with
renewal shared between copies), extra headers and custom certificate
authorities, tool approval with word-level diffs, rules, health checks, the
call log, Try it's explanation, and the local setup with `make demo`.
