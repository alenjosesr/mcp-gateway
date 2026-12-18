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
  tokens, where models start picking the wrong tool.
- **Health checks and a call log.** Who called what, the result and how long
  it took. Arguments and results are never logged.
- **Notifications.** Slack or any webhook hears when tools wait for review
  (with a link to Approvals), when a server goes down or comes back, when a
  sign-in keeps being refused, and when an app key is about to expire. Set up
  under Settings, with a test button and each channel's delivery status.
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
| **Activity**: every call and change; never arguments or results | **Try it**: why an app can or can't call a tool |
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

The workflow pins its actions to full commits and never uses
`pull_request_target`.


```sh
export MCPGW_URL=https://mcp.example.com MCPGW_ADMIN_KEY=mgwa_...
mcpgw apply -f gateway/ --dry-run     # the plan: what would be created, changed, switched off
mcpgw apply -f gateway/ --prune       # apply; entries missing from the files are switched off
mcpgw propose tickets --url https://tickets.staging.example.com/mcp   # review tools before a rollout
mcpgw export -o approved.lock.yaml    # the approved tool definitions, the same text every time
```

`mcpgw` comes with the gateway's Python package; in a pipeline,
`uvx --from git+https://github.com/alenjosesr/mcp-gateway mcpgw ...` runs it
without installing anything (pin a tag or commit). Exit codes: 0 done, 1 the files or the key are wrong
(each problem names the file and line, and nothing is changed), 2 wrong
command line, 3 the gateway can't be reached, 4 `propose --fail-if-pending`
while definitions wait for review.

- **Admin keys** (`mgwa_…`) are made under Settings › Admin keys, shown once,
  stored as a hash, and expire. Each belongs to one source and may `plan`
  (dry runs only), `apply` (which includes the plan), `propose`, or a mix. A key changes only its own source's entries, its rules
  may name only its own servers (plus servers an admin adds to the key), and
  it never works on `/mcp` or the rest of the admin API. App keys and company
  tokens never work on these endpoints.
- **Secrets are references**, never values: `${env:MCPGW_SECRET_SUPPORT_PLATFORM__TOKEN_SECRET}`
  from control's environment, or `${file:support-platform/docs-key}` from
  `MCPGW_SECRETS_DIR`. They must start with the file's source. Control stores
  them encrypted and reads them again every minute (`MCPGW_SECRET_REFRESH`).
- **Allowed hosts stay the admin's.** Files may add a public HTTPS host whose
  addresses are public. An internal host, an IP address or plain HTTP needs an
  admin to allow that host for the source first (Settings › Allowed hosts,
  *Sources*). An address another source registered can't be registered again.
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
| `MCPGW_ENCRYPTION_KEYS_FILE` | required | One Fernet key per line, newest first. `mcpgw keygen` makes one |
| `MCPGW_PUBLIC_URL` | `http://localhost:8080` | The address apps use. Must be HTTPS unless it is `localhost` |
| `MCPGW_ROLE` | `all` | `gateway`, `control` or `all` |
| `MCPGW_MAX_STALE` | `5m` | How long a copy keeps serving without reaching Postgres. After that it refuses calls with a clear message |
| `MCPGW_LOG_DAYS` | `7` | How long the call log is kept |
| `MCPGW_LOCAL_SETUP` | `false` | Laptop mode: allows `host.containers.internal` |
| `MCPGW_ALLOWED_HOSTS` | | Extra `Host` header values to accept, comma separated |
| `MCPGW_MAX_RESULT_BYTES` | `1048576` (1 MB) | Largest tool result passed on, at least 1024. Larger results, and compressed ones, are refused with a clear message |
| `MCPGW_DRAIN` | `10s`, at most `5m` | On SIGTERM: how long a copy reports not ready while still taking calls. Then running calls get 35 s, so allow drain + 35 s and a margin to stop (compose sets `stop_grace_period: 50s`) |
| `MCPGW_UI_URL` | the public URL | Where people open the UI, if not the public URL. The admin API only accepts requests from this origin (for the Vite dev server: `http://localhost:5173`). Links in notifications point here |
| `MCPGW_METRICS_TOKEN` | | Bearer token Prometheus must send for `/metrics`, at least 16 characters. Unset, `/metrics` is off (404). `MCPGW_METRICS_TOKEN_FILE` reads it from a file, such as a mounted secret |
| `MCPGW_TRACE_LINK` | | Address of a trace in your tracing tool, with `{trace_id}` in it. Activity then links each call's trace ID there |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | | Where traces and metrics go, over OTLP/HTTP (`http://collector:4318`). Nothing is sent without it. `OTEL_SERVICE_NAME`, `OTEL_TRACES_SAMPLER`, `OTEL_TRACES_SAMPLER_ARG` and the other standard `OTEL_` variables work as usual |
| `MCPGW_PROXY` | | Company HTTP(S) proxy, such as `http://proxy.example.com:3128`. Only hosts marked *public* go through it, token services included; internal hosts never do. The gateway refuses public names its own DNS resolves to private, loopback, link-local or metadata addresses, but the proxy resolves them itself, so **the proxy must block cloud metadata (169.254.169.254 and friends) and internal ranges** |
| `MCPGW_SECRETS_DIR` | `/run/secrets/mcpgw` | The only folder token files, client certificate files and `${file:…}` references are read from. Paths must stay inside it, also after following links (Kubernetes `..data` links work) |
| `MCPGW_SECRET_REFRESH` | `1m` | How often control reads `${env:…}` and `${file:…}` references of sign-ins from files again, and stores a changed secret |
| `MCPGW_SECRET_<SOURCE>__<NAME>` | | Secrets for `${env:…}` references in a source's files, in control's environment. `<SOURCE>` is the source in capitals with `-` as `_` |
| `MCPGW_NOTIFY_RETRY` | `30s` | Wait before retrying a failed notification. Doubles each time, up to 1 hour |
| `MCPGW_NOTIFY_ATTEMPTS` | `6` | Attempts per notification before it is marked failed. A 4xx answer (except 408 and 429) fails at once |
| `MCPGW_NOTIFY_REPEAT` | `30m` | The same alert goes to a channel at most once in this time |
| `FORWARDED_ALLOW_IPS` | | uvicorn's setting: the proxy addresses whose `X-Forwarded-For` is trusted. Set it behind a proxy, or wrong passwords from anyone slow down everyone behind it |

The `mcpgw apply`, `propose` and `export` commands read `MCPGW_URL` (the
gateway's address) and `MCPGW_ADMIN_KEY` (or `--key-file`).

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
seven rules in ADR section 22 has its own test.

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
