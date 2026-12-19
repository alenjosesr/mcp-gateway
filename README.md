<p align="center">
  <img src="docs/images/logo.svg" width="112" alt="mcp-gateway logo: many servers through one gate to one app">
</p>

<h1 align="center">mcp-gateway</h1>

<p align="center">
  One address for all your MCP servers.<br>
  Approved tools only, signed in for every app.
</p>

<p align="center">
  <a href="https://github.com/alenjosesr/mcp-gateway/actions/workflows/ci.yml"><img src="https://github.com/alenjosesr/mcp-gateway/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0"></a>
</p>

AI apps connect to the gateway with one key. The gateway signs in to each
server for them, shows each app only the tools it may use, and only tool
descriptions an admin approved.

![Overview: what needs you, calls, errors, slowest calls, servers and gateway copies](docs/images/screens/overview.png)

The design and every decision behind it are in
[ADR 0001](docs/adr/0001-mcp-gateway-and-registry.md). The idea comes from the
article [An MCP registry and gateway](https://alenjoses.com/blog/mcp-registry-and-gateway/).
This is **release 1.1**: release 1 (Core) plus what we learned connecting
Claude Code to it.

## What it does

- **Registry.** Add a server by its address. The gateway reads its tools, and
  each tool waits for an admin's approval. Apps only ever see approved
  definitions. A changed description goes back to review before it reaches a
  model.
- **Sign-in to servers.** `none`, a fixed header, Basic, or a *service token*:
  client ID and secret swapped for a short-lived token, renewed in the
  background. Copies share one token through a Postgres lock, so a renewal
  never cancels another copy's token. Secrets are encrypted and tied to the
  addresses they may be sent to.
- **Rules.** App → server → tools. A tool an app may not use is hidden, and
  calling it by name gets the same answer as a tool that doesn't exist.
- **Ready for coding agents.** Each app gets its own server instructions
  (which servers it can use and how many tools each), one address per server
  (`/mcp/tickets`) as well as one for everything (`/mcp`), and a notice when
  its tools change. Results are capped at 1 MB so one call can't flood a
  model's context.
- **Context budget per app.** How many tools each app is served and about how
  many tokens their definitions take in the model's context (an estimate: 4
  characters of JSON per token), which tools it never calls, and one click to
  take them out of its rules. Overview flags apps past 50 tools or about 30k
  tokens, where models start picking the wrong tool. Rules for some groups
  count in full: the figures are for the longest list anyone using the app gets.
- **Health checks and a call log.** Who called what, the result and how long
  it took. Arguments and results are never logged.
- **Notifications.** Slack or any webhook hears when tools wait for review
  (with a link to Approvals), when a server goes down or comes back, when a
  sign-in keeps being refused, and when an app key is about to expire. Set up
  under Settings, with a test button and each channel's delivery status.
  Webhooks are signed, so a receiver can check they came from the gateway.
- **Try it.** Why an app can or can't call a tool, step by step. When it may,
  an admin can run the tool as that app, through the same checks as the app's
  own calls (rules, limits, result cap, sign-in). It always asks first and
  shows exactly what is sent; a tool not marked read-only needs its name
  typed. It never runs a tool whose server signs in as the calling person,
  and the call log names the admin who ran it.
- **Admin UI** with the whole path: add a server, approve its tools, create an
  app, copy the connect command.

Postgres is the only dependency. One image runs as `gateway` (calls), `control`
(UI, registry, checks) or `all`. For Kubernetes and OpenShift, see
[deploy/README.md](deploy/README.md).

## See it in one command

You need Podman (or Docker) with compose, and [uv](https://docs.astral.sh/uv/).

```sh
make demo                  # port 8080; if it's taken: make demo DEMO_PORT=8090
```

This starts the gateway, Postgres and the sample servers, then fills them the
way a person would: both sample servers added and tested, their read-only
tools approved, `delete_ticket` left waiting for review, three apps, and real
calls through `/mcp`, some of them refused. A small traffic service keeps the
apps calling, so the charts move. Open the address it prints and log in as
`admin` / `mcp-gateway-demo`. `make down` stops everything.

| | |
|---|---|
| ![Servers](docs/images/screens/servers.png) | ![A server: tools, approvals, connection and sign-in](docs/images/screens/server-detail.png) |
| **Servers**: does it work, who owns it | **A server**: each tool's approval, the sign-in and its token |
| ![Approvals](docs/images/screens/approvals.png) | ![An app's rules](docs/images/screens/app-detail.png) |
| **Approvals**: new and changed definitions, word by word | **An app**: which tools it may use, its keys, how to connect |
| ![Activity](docs/images/screens/activity.png) | ![Try it](docs/images/screens/try-it.png) |
| **Activity**: every call and change; never arguments or results | **Try it**: why an app can or can't call a tool, and running it as that app |
| ![Add a server](docs/images/screens/add-server.png) | ![Tools](docs/images/screens/tools.png) |
| **Add a server**: address, sign-in, test, tools, apps | **Tools**: who can call what |

## Run it on your laptop

To start empty and add things yourself:

```sh
make up            # or: podman compose up -d --build
```

The command prints a one-time admin link. Open it, set a password, and follow
*Getting started*. The local setup includes two sample servers that the add
form offers: `tickets` (signs in with a client ID and secret against a sample
token service) and `docs` (a fixed API key).

| Port (localhost only) | What |
|---|---|
| 8080 | Gateway and UI. Apps connect to `http://localhost:8080/mcp` |
| 9000 / 9001 | Sample token service and tickets server |

Port 8080 taken? `MCPGW_HTTP_PORT=8090 make up`.

**A second copy.** The compose file names its stack `mcp-gateway`, so `make up`
or `make demo` in a second clone on the same computer takes over the first
one's containers and data. Give the second copy its own name and ports:

```sh
export COMPOSE_PROJECT_NAME=mcp-gateway-2 SAMPLE_TOKENS_PORT=9100 SAMPLE_TICKETS_PORT=9101
MCPGW_HTTP_PORT=8180 make up     # make demo takes DEMO_PORT=8180 instead
```

`make demo` also builds the images; set `MCPGW_IMAGE` and `MCPGW_SAMPLES_IMAGE`
too if the two clones hold different code.

Connect Claude Code with the key from the *Apps* page:

```sh
claude mcp add --transport http gateway http://localhost:8080/mcp \
  --header "Authorization: Bearer mgw_..."
```

### Claude Code: one address or one per server

`/mcp` offers every tool the app may use, named `<server>_<tool>`, so Claude
Code shows `mcp__gateway__tickets_get_ticket`. `/mcp/<server>` offers just
that server's tools with short names (`mcp__tickets__get_ticket`). It uses the
same key and the same rules and can only narrow them: a server the app may not
use looks empty. The app's page gives the command for each.

For a project, commit a `.mcp.json` that reads the key from the environment,
so no key ends up in Git:

```json
{
  "mcpServers": {
    "tickets": {
      "type": "http",
      "url": "http://localhost:8080/mcp/tickets",
      "headers": { "Authorization": "Bearer ${MCPGW_KEY}" }
    }
  }
}
```

```sh
export MCPGW_KEY=mgw_...
```

Claude Code loads only tool names and server instructions until it needs a
tool, so the gateway's instructions name each server the app can use, with
its description and tool count (under Claude Code's 4,096-character limit).
When an admin changes an app's rules, connected clients on the 2026-07-28
protocol are told to list again. Clients on 2025-11-25 pick up the change the
next time they list; the gateway doesn't advertise a notice it can't send.

Other commands: `make logs`, `make admin-link` (a new link, for example after
losing the password), `make down`.

## Configuration in Git

Servers, sign-ins, apps and rules can live in a team's repository instead of
the UI. A pipeline sends them to the gateway with `mcpgw apply`, and the UI
shows each entry with a **Git: source** badge, read-only. Tool approval stays
in the UI.

```yaml
source: support-platform          # every file names its source
servers:
  - name: tickets
    url: https://tickets.internal.example.com/mcp
    sign_in: company-token
apps:
  - name: support-assistant
    rules:
      - server: tickets
        tools: [get_ticket, search_tickets]
```

[`examples/gitops/`](examples/gitops/) has a complete folder (sign-ins,
servers, apps) and a [GitHub Actions workflow](examples/gitops/github-actions.yaml)
that shows the plan on a pull request and applies it on `main`, with two keys:

- **A plan key** (permission `plan`) for pull requests. A pull request from a
  branch of the repository runs code nobody has reviewed yet, and it gets the
  repository's secrets, so its key can only show the plan: the gateway
  refuses anything but `--dry-run` with it (403).
- **An apply key** (permission `apply`) only for the job that runs on pushes
  to `main`. Store it as a secret of a GitHub *environment* (`production`)
  restricted to the `main` branch, optionally with required reviewers, never
  as a repository secret, so no workflow on another branch can read it.

The workflow pins its actions and mcp-gateway itself to full commits, runs
`mcpgw` from its lockfile, and never uses `pull_request_target`.


```sh
export MCPGW_URL=https://mcp.example.com MCPGW_ADMIN_KEY=mgwa_...
mcpgw apply -f gateway/ --dry-run     # the plan: what would be created, changed, switched off
mcpgw apply -f gateway/ --prune       # apply; entries missing from the files are switched off
mcpgw propose tickets --url https://tickets.staging.example.com/mcp   # review tools before a rollout
mcpgw export -o approved.lock.yaml    # the approved tool definitions, the same text every time
```

`mcpgw` comes with the gateway's Python package. A pipeline holds an admin
key, so it runs `mcpgw` from a checkout of mcp-gateway at a full commit, with
`uv run --locked --no-dev --project <checkout> mcpgw ...`: every dependency is
then the locked version with its hash, never one published since (the example
workflow checks the commit and does this). Exit codes: 0 done, 1 the files or the key are wrong
(each problem names the file and line, and nothing is changed), 2 wrong
command line, 3 the gateway can't be reached, 4 `propose --fail-if-pending`
while definitions wait for review.
The admin key goes only to an `https://` `MCPGW_URL`, or to plain `http://`
on this computer (`localhost`, `127.0.0.0/8`, `::1`); anything else needs
`--insecure-http` and prints a warning.

- **Admin keys** (`mgwa_…`) are made by an admin under Settings › Admin keys
  (viewers can see them, not make or revoke them), shown once, stored as a
  hash, and expire. Each belongs to one source and may `plan` (dry runs only),
  `apply` (which includes the plan), `propose`, or a mix. A key with `apply`
  or `propose` is an editor for its own source only: it changes only that
  source's entries, and its rules may name only its own servers (plus servers
  an admin adds to the key). It works only on `/api/apply`, `/api/propose`,
  `/api/export` and `/api/whoami`; everywhere else in the admin API (approving
  tools, settings, keys) it is refused with 403, and on `/mcp` with 401. App
  keys, company tokens and console logins never work on these four endpoints.
- **Secrets are references**, never values: `${env:MCPGW_SECRET_SUPPORT_PLATFORM__TOKEN_SECRET}`
  from control's environment, or `${file:support-platform/docs-key}` from
  `MCPGW_SECRETS_DIR`. They must start with the file's source. Control stores
  them encrypted and reads them again every minute (`MCPGW_SECRET_REFRESH`).
- **Allowed hosts stay the admin's.** Files may add a public HTTPS host whose
  addresses are public. An internal host, an IP address or plain HTTP needs an
  admin to allow that host for the source first (Settings › Allowed hosts,
  *Sources*). An address another source registered can't be registered again.
- **Servers from files are always reviewed.** A file can't set
  `on_change: accept` (new tools approved automatically), or a team could
  approve its own tools; only the local setup allows it. An admin can choose
  it for a test server on the server's page, and files that leave
  `on_change` out keep that choice, until the files (or anyone) change the
  server's address or sign-in: then it is back to review.
- **An admin can switch any entry off**, and `apply` never switches it back
  on. `--prune` switches entries that left the files to *pruned* (never
  deletes them), and `apply` switches them on again when they return. Pruned
  entries can be deleted in the UI.
- Apply is idempotent: a second run changes nothing, and an unchanged sign-in
  keeps its token.

## Settings

Everything is an environment variable starting with `MCPGW_`. The program
checks them at start and explains any it can't use. `mcpgw check-config`
checks without starting.

| Variable | Default | What |
|---|---|---|
| `MCPGW_DATABASE_URL` | required | `postgresql://user:pass@host/db`. Needs a direct connection (no transaction pooler), for `LISTEN` |
| `MCPGW_DATABASE_URL_FILE` | | A file holding that address instead, such as a mounted Secret, so the password isn't in the environment. Set one of the two |
| `MCPGW_ENCRYPTION_KEYS_FILE` | required | One Fernet key per line, newest first. `mcpgw keygen` makes one |
| `MCPGW_PUBLIC_URL` | `http://localhost:8080` | The address apps use. Must be HTTPS unless it is `localhost` |
| `MCPGW_ROLE` | `all` | `gateway`, `control` or `all` |
| `MCPGW_MAX_STALE` | `5m` | How long a copy keeps serving without reaching Postgres. After that it refuses calls with a clear message |
| `MCPGW_LOG_DAYS` | `7` | How long the call log is kept |
| `MCPGW_LOCAL_SETUP` | `false` | Laptop mode: allows `host.containers.internal` |
| `MCPGW_ALLOWED_HOSTS` | | Extra `Host` header values to accept, comma separated |
| `MCPGW_MAX_RESULT_BYTES` | `1048576` (1 MB) | Largest tool result passed on, at least 1024. Larger results, and compressed ones, are refused with a clear message |
| `MCPGW_TRY_IT_RUNS_PER_MINUTE` | `10` | Tools each admin may run from Try it per minute, per control copy. `0` switches running from Try it off; explaining still works |
| `MCPGW_DRAIN` | `10s`, at most `5m` | On SIGTERM: how long a copy reports not ready while still taking calls. Then running calls get 35 s, so allow drain + 35 s and a margin to stop (compose sets `stop_grace_period: 50s`) |
| `MCPGW_UI_URL` | the public URL | Where people open the UI, if not the public URL. The admin API only accepts requests from this origin (for the Vite dev server: `http://localhost:5173`). Links in notifications point here |
| `MCPGW_METRICS_TOKEN` | | Bearer token Prometheus must send for `/metrics`, at least 16 characters. Unset, `/metrics` is off (404). `MCPGW_METRICS_TOKEN_FILE` reads it from a file, such as a mounted secret |
| `MCPGW_TRACE_LINK` | | Address of a trace in your tracing tool, with `{trace_id}` in it. Activity then links each call's trace ID there |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | | Where traces and metrics go, over OTLP/HTTP (`http://collector:4318`). Nothing is sent without it. `OTEL_SERVICE_NAME`, `OTEL_TRACES_SAMPLER`, `OTEL_TRACES_SAMPLER_ARG` and the other standard `OTEL_` variables work as usual |
| `MCPGW_PROXY` | | Company HTTP(S) proxy, such as `http://proxy.example.com:3128`. Only hosts marked *public* go through it, token services included; internal hosts never do. The gateway refuses public names its own DNS resolves to private, loopback, link-local or metadata addresses, but the proxy resolves them itself, so **the proxy must block cloud metadata (169.254.169.254 and friends) and internal ranges** |
| `MCPGW_SECRETS_DIR` | `/run/secrets/mcpgw` | The only folder token files, client certificate files and `${file:…}` references are read from. Paths must stay inside it, also after following links (Kubernetes `..data` links work) |
| `MCPGW_SECRET_REFRESH` | `1m` | How often control reads `${env:…}` and `${file:…}` references of sign-ins from files again, and stores a changed secret |
| `MCPGW_SECRET_<SOURCE>__<NAME>` | | Secrets for `${env:…}` references in a source's files, in control's environment. `<SOURCE>` is the source in capitals with `-` as `_` |
| `MCPGW_OIDC_ISSUER` | | Your company login's issuer, such as `https://sso.example.com/realms/acme`. Set, `/mcp` also accepts its tokens (see below). Must be HTTPS unless it is `localhost` |
| `MCPGW_OIDC_AUDIENCE` | `<public URL>/mcp` | What company tokens must be issued for (`aud`). For Entra ID, the gateway API's client ID |
| `MCPGW_OIDC_PRESET` | required with the issuer | `keycloak`, `entra`, `okta`, `auth0` or `generic` (RFC 9068): where the token names the client, and how to tell a person from an app. There is no default, because a wrong guess could read an app's token as a person's |
| `MCPGW_OIDC_PERSON_CLAIM` | | `generic` only: the claim that marks a person, as `claim` or `claim=value` (for example `uid` or `idtyp=user`). Without it, no `generic` token is a person, so rules with groups match nobody |
| `MCPGW_OIDC_CLIENT_ID_CLAIMS` | from the preset | Claims holding the client ID, comma separated, first found wins. Never `sub` |
| `MCPGW_OIDC_GROUPS_CLAIM` | `groups` | Claim holding a person's groups. A namespaced name like `https://example.com/groups` works |
| `MCPGW_UI_OIDC_CLIENT_ID` | | Company login for the console: the client ID of the console's own OIDC client. Needs `MCPGW_OIDC_ISSUER`, `MCPGW_OIDC_PRESET` and `MCPGW_ADMIN_GROUPS` (see below) |
| `MCPGW_UI_OIDC_CLIENT_SECRET` | | That client's secret, when it is confidential. `MCPGW_UI_OIDC_CLIENT_SECRET_FILE` reads it from a file, such as a mounted secret |
| `MCPGW_UI_OIDC_NAME` | `company login` | The name on the login button: "Sign in with *Acme*" |
| `MCPGW_UI_OIDC_SCOPES` | `openid profile email` | Scopes the console asks for. Add `groups` if your login only sends groups for that scope (Okta) |
| `MCPGW_ADMIN_GROUPS` | required with the console client | Groups whose people may change everything, comma separated, as the login sends them (Keycloak: `/console-admins`; Entra ID: the group's object ID). No default: the gateway doesn't start without it |
| `MCPGW_VIEWER_GROUPS` | | Groups whose people may see everything except secrets and change nothing. Everyone else gets no access |
| `MCPGW_LOG_PEOPLE` | `hash` | How the call log names the person behind a company token, and the admin behind a Try it run: `hash` (a keyed hash: the same person gets the same label on every copy, but it can't be turned back into a name), `id` (their `sub`; for a Try it run, the admin's login name) or `none` |
| `MCPGW_NOTIFY_RETRY` | `30s` | Wait before retrying a failed notification. Doubles each time, up to 1 hour |
| `MCPGW_NOTIFY_ATTEMPTS` | `6` | Attempts per notification before it is marked failed. A 4xx answer (except 408 and 429) fails at once |
| `MCPGW_NOTIFY_REPEAT` | `30m` | The same alert goes to a channel at most once in this time |
| `FORWARDED_ALLOW_IPS` | | uvicorn's setting: the proxy addresses whose `X-Forwarded-For` is trusted. Set it behind a proxy to the proxy's own addresses (never `*` when other pods can reach the gateway: they could claim any address), or wrong passwords from anyone slow down everyone behind it |

The `mcpgw apply`, `propose` and `export` commands read `MCPGW_URL` (the
gateway's address) and `MCPGW_ADMIN_KEY` (or `--key-file`).

### Company tokens for apps

With `MCPGW_OIDC_ISSUER` set, an app may send a token from your company login
on `/mcp` instead of an app key, for example a service that already gets
tokens with the client credentials grant. App keys keep working.

- A token counts only if your login signed it, it has an expiry time (30 s of
  clock difference is allowed), and its audience is `MCPGW_OIDC_AUDIENCE`.
  Configure your login to put that audience into tokens for the gateway (in
  Keycloak, an *Audience* mapper; in Auth0 and Okta, the API's identifier).
- **The app** is the client ID from the token (`azp`, `client_id`, `appid` or
  `cid`, as the preset says). Add it on the app's page under *Company
  tokens*. A valid token whose client ID no app has gets 401 and shows up on
  the Apps page under *Unknown apps*, where one click adds it to an app.
- **The person** is the token's `sub`, but only when the preset says a
  person is behind the token. A client-credentials token has no person.
- **Groups on rules.** A rule can say "only for people in these groups", by
  the ID your login sends (Keycloak: the group path such as `/support-leads`;
  Entra ID: the group's object ID). Such a rule never matches an app key or a
  token without a person. Entra ID leaves the groups out when a person is in
  more than 200; those people then match no group rule.
- **Upgrading from 1.1:** finish the rollout before you set up company
  tokens or groups, and never edit app rules on a 1.1 copy during a rollback.
  1.1 doesn't know groups and saves a group rule as a rule for everyone
  ([docs/upgrading.md](docs/upgrading.md)).
- Tokens made for `/mcp` never work on the admin API.

| Preset | Client ID | A person when |
|---|---|---|
| `keycloak` | `azp` | the token has a login session (`sid`), no `client_id` claim, and the user isn't `service-account-…` |
| `entra` | `azp` (v2.0), `appid` (v1.0) | `idtyp` is `user`, or without `idtyp`, the token has `scp` |
| `okta` | `cid` | the token has `uid` (custom authorization servers) |
| `auth0` | `azp`, `client_id` | `sub` is a user ID (`provider\|id`) and `gty` isn't `client-credentials` |
| `generic` | `client_id` | only when `MCPGW_OIDC_PERSON_CLAIM` is set and present |

Each test needs a positive, documented sign of a person. "`sub` isn't the
client ID" is not one: a Keycloak service account's `sub` is its user's ID,
and an Entra app-only token's is the service principal's.

For Entra ID, set the gateway API's `requestedAccessTokenVersion` to `2` and
use the tenant's v2.0 issuer, `https://login.microsoftonline.com/<tenant>/v2.0`.
One issuer is accepted; multi-tenant logins are not supported. The keys are
read from the login's discovery document, again every hour and when a token
names a key the gateway doesn't know (at most every 30 s). The gateway
reaches the login directly, not through `MCPGW_PROXY`.

### Company login for the console

People can sign in to the console with your company login instead of the
local admin's password. It uses the authorization code flow with PKCE, and
what each person may do follows their groups:

- people in `MCPGW_ADMIN_GROUPS` are **admins**: they may change everything;
- people in `MCPGW_VIEWER_GROUPS` are **viewers**: they see every page, but
  every button that changes something is dimmed with "Viewers can't change
  this", and the server refuses their changes (403) anyway;
- anyone else gets a "You don't have access to this console yet" page, and
  no session.

The role is decided at each sign-in and kept for the session (8 hours, or
until they log out). Changing `MCPGW_ADMIN_GROUPS` or `MCPGW_VIEWER_GROUPS`
ends every company session at the next restart, so a removed group can't
linger; removing a person from a group at the login takes effect at their next
sign-in. Logging out ends the console session and, if the login supports it,
sends the browser to the login's own logout.

**The local admin stays.** The login page keeps a small *Local admin* link: the
way in when the company login is down, with the password from
`mcpgw admin-link`. Keep that password somewhere safe for that day.

Nothing made for `/mcp` works on the console or its API (app keys and company
tokens alike), and the console's session cookie never works on `/mcp`.

Sessions are stored so that 1.1 copies can't read them: during a rolling
upgrade or a rollback, a 1.1 copy shows the login page instead of taking a
viewer for the admin ([docs/upgrading.md](docs/upgrading.md)).

**Keycloak example.** In the realm the gateway already uses for
`MCPGW_OIDC_ISSUER`, create a client for the console:

| Setting | Value |
|---|---|
| Client ID | `mcp-gateway-console` |
| Client authentication | On (confidential); copy the secret from *Credentials* |
| Authentication flow | *Standard flow* only (no direct access grants, no service account) |
| Valid redirect URIs | `https://gateway.example.com/api/auth/oidc/callback` |
| Valid post logout redirect URIs | `https://gateway.example.com/login` |
| Advanced > Proof Key for Code Exchange | `S256` |

Then, under *Client scopes > mcp-gateway-console-dedicated > Add mapper > By
configuration > Group Membership*: token claim name `groups`, *Full group path*
on, *Add to ID token* on. Create the groups `console-admins` and
`console-viewers` and put people in them. Then:

```sh
MCPGW_OIDC_ISSUER=https://sso.example.com/realms/acme
MCPGW_OIDC_PRESET=keycloak
MCPGW_UI_OIDC_CLIENT_ID=mcp-gateway-console
MCPGW_UI_OIDC_CLIENT_SECRET_FILE=/run/secrets/mcpgw/console-client-secret
MCPGW_UI_OIDC_NAME=Acme
MCPGW_ADMIN_GROUPS=/console-admins
MCPGW_VIEWER_GROUPS=/console-viewers
```

The redirect URI is `MCPGW_UI_URL` (by default the public URL) plus
`/api/auth/oidc/callback`. Other logins work the same way: register a web
application with that redirect URI, and make sure its ID token (or, failing
that, its userinfo answer) carries the groups claim (`MCPGW_OIDC_GROUPS_CLAIM`).
In Entra ID, turn on *groups* in the token configuration and use the groups'
object IDs; in Okta, add a groups claim to the ID token.

**Monitoring.** With `MCPGW_METRICS_TOKEN` set, every copy serves Prometheus
metrics at `/metrics` (`mcpgw_calls_total`, `mcpgw_call_duration_seconds`,
`mcpgw_servers`, `mcpgw_token_expires_in_seconds`, ...) to requests with
`Authorization: Bearer <token>`. They hold no secrets or people, but they do
name apps, servers and tools and show traffic, so without the token `/metrics`
is off. The compose setup makes a random token at the first start
(`podman compose exec gateway cat /var/lib/mcpgw/metrics/token`).
[`deploy/monitoring/`](deploy/monitoring/) has a Grafana dashboard,
Prometheus alert rules, a collector config, and for Kubernetes a Secret and a
ServiceMonitor or scrape job;
`OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318 podman compose --profile monitoring up`
runs them locally (Grafana on port 3000, Prometheus on 9090). Traces export
only a fixed list of fields: never arguments, results, credentials or the
caller (ADR section 16).

To change the encryption key: add the new key at the top of the file and
restart the copies (they decrypt with either key, and encrypt with the first).
Then run `mcpgw rotate-key` to re-encrypt every stored secret with it, and
remove the old key.

### Checking a webhook's signature

A webhook channel gets a signing secret when it is saved (shown once; make a
new one under Edit), unless you bring your own or turn signing off. Each
message then carries `X-MCPGW-Timestamp` (Unix seconds) and
`X-MCPGW-Signature: v1=<hex>`, the HMAC-SHA256 of `<timestamp>.<body>` with
the secret. Check it against the raw body, before parsing the JSON, and refuse
old timestamps so a recorded message can't be replayed:

```python
import hashlib, hmac, time

def verify(secret: str, timestamp: str, signature: str, body: bytes) -> bool:
    expected = "v1=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature) and abs(time.time() - int(timestamp)) < 300
```

Slack channels aren't signed: a Slack webhook address is itself the secret.

## Verifying images

Released images are `ghcr.io/alenjosesr/mcp-gateway` and
`ghcr.io/alenjosesr/mcp-gateway-samples`, for `linux/amd64` and `linux/arm64`,
tagged `v1.2.3`, `1.2.3`, `1.2` and `latest` (a pre-release such as
`v1.2.3-rc.1` gets only its own two tags). They come only from this
repository's [image workflow](.github/workflows/images.yml), started by a
version tag on a commit that is on main. Each one is signed with
[cosign](https://docs.sigstore.dev/) without a key: the signature is tied to
that workflow and tag through GitHub's OIDC token and logged in the public
Rekor log. Check before you run one. You need cosign 3 or later.

**The signature.** Works for the tag, the digest, and each architecture:

```sh
cosign verify ghcr.io/alenjosesr/mcp-gateway:v0.1.0 \
  --certificate-identity-regexp '^https://github\.com/alenjosesr/mcp-gateway/\.github/workflows/images\.yml@refs/tags/v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

This accepts any release. When you know the version, the exact identity is
stricter: `--certificate-identity
https://github.com/alenjosesr/mcp-gateway/.github/workflows/images.yml@refs/tags/v0.1.0`.
Only a version tag publishes, and v* tags are protected (only maintainers can
create one, none can be moved or deleted; see CONTRIBUTING.md, "Releasing"),
so an image signed from a branch fails these checks.

**The SBOM** (SPDX JSON, made by [syft](https://github.com/anchore/syft)) is
attached to each architecture's image, because the two hold different
binaries. Look up the digest for yours, then verify and read it:

```sh
digest=$(podman manifest inspect ghcr.io/alenjosesr/mcp-gateway:v0.1.0 |
  jq -r '.manifests[] | select(.platform.architecture == "amd64") | .digest')
# With Docker: docker buildx imagetools inspect --raw ghcr.io/alenjosesr/mcp-gateway:v0.1.0 | jq ...

cosign verify-attestation --type spdxjson \
  --certificate-identity-regexp '^https://github\.com/alenjosesr/mcp-gateway/\.github/workflows/images\.yml@refs/tags/v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  "ghcr.io/alenjosesr/mcp-gateway@$digest" | jq -r .payload | base64 -d | jq '.predicate.packages | length'
```

**Build provenance** ([SLSA](https://slsa.dev/spec/v1.0/provenance): which
workflow, commit and runner built it) is a GitHub artifact attestation, also
pushed next to the image:

```sh
gh attestation verify oci://ghcr.io/alenjosesr/mcp-gateway:v0.1.0 \
  --repo alenjosesr/mcp-gateway \
  --cert-identity https://github.com/alenjosesr/mcp-gateway/.github/workflows/images.yml@refs/tags/v0.1.0 \
  --source-ref refs/tags/v0.1.0 \
  --deny-self-hosted-runners
```

`--signer-workflow` would accept the workflow from any branch, so the command
checks the full identity (workflow and tag) instead, and that the source was
that tag. For `latest`, swap `--cert-identity` for `--cert-identity-regex`
with the same pattern as above, and drop `--source-ref`.

`gh` reads the attestation from GitHub's API, which needs `gh auth login`; add
`--bundle-from-oci` to read it from the registry instead. The same commands
work for `mcp-gateway-samples`. To build both architectures yourself:
`make image-multiarch` (Podman, nothing is pushed).

## Develop

You need [uv](https://docs.astral.sh/uv/), Node 24 and Podman.

```sh
make install       # Python and UI dependencies
make lint
make test          # unit + integration: real Postgres in Podman, real sample servers, two gateway copies
make e2e           # builds the images, starts the compose stack, runs tests/e2e
make ui-e2e        # browser tests (Playwright, installed Chrome) on a fresh stack
make help          # everything else
```

With Docker instead of Podman, add `CONTAINER=docker` to the make commands.
The images are `localhost/mcp-gateway:dev` and `localhost/mcp-gateway-samples:dev`;
set `MCPGW_IMAGE` and `MCPGW_SAMPLES_IMAGE` to build or test other tags.
See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request, and
[SECURITY.md](SECURITY.md) to report a security problem.

The integration tests start their own Postgres container (in memory, removed
afterwards) and run two gateway copies as separate processes. Each of the
seven rules in ADR section 22 has its own test. The company login tests start
a Keycloak container (`quay.io/keycloak/keycloak`) with a throwaway realm; the
browser test of the console's company login also needs the built UI
(`make ui`) and Google Chrome, and is skipped without them.

What failed while building this, why, and what we changed is in the
[build log](docs/build-log.md). Read it before changing renewal, health checks
or the compose setup.

## Layout

```
src/mcpgw/
  app.py, cli.py, settings.py   starting the program, its commands and settings
  gateway/                      /mcp: tools from the snapshot, rules, calls, limits, call log
  registry/                     the in-memory snapshot and change notices (LISTEN/NOTIFY)
  sign_in/                      sign-in types, token renewal, headers
  api/                          the admin API behind the UI
  db/                           models and migrations
  health.py, approvals.py, rules.py, egress.py, crypto.py, ...
ui/                             the React admin UI (built into the image)
samples/                        sample token service, MCP servers and demo traffic (local setup and tests only)
scripts/seed_demo.py            fills a running local setup for `make demo`
tests/                          unit, integration (Podman), e2e (compose or kind)
deploy/                         Kustomize for Kubernetes and OpenShift, and a dev overlay for kind
deploy/monitoring/              Grafana dashboard, Prometheus alert rules, collector config
examples/gitops/                one team's configuration in Git, and a GitHub Actions workflow for it
docs/adr/                       the design
docs/build-log.md               what broke and how it was fixed
docs/images/                    logo, social preview, screenshots (ui/scripts/ renders them)
```

## Status

Release 1.1 of the ADR: release 1 plus per-app instructions, per-server
addresses, honest capabilities, result size limits, draining on shutdown,
reused connections to servers, p95 latency per app and server, and a layout
for phones and tablets. Company login, files in Git, Kubernetes manifests and
metrics come in release 2; self-registration and several copies per server in
release 3. See the ADR's build order (section 23).

## License

[Apache-2.0](LICENSE)
