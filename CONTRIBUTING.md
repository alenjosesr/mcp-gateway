# Contributing

Thanks for helping. Start with the [README](README.md) and
[ADR 0001](docs/adr/0001-mcp-gateway-and-registry.md): the ADR says what the
gateway does and why, and changes to behaviour should match it or update it.

## Set up

You need Python 3.13 with [uv](https://docs.astral.sh/uv/), Node 24, and Podman
(or Docker) with compose.

```sh
make install     # Python and UI dependencies
make demo        # a running, filled-in gateway to look at
make help        # every command
```

## Before you open a pull request

```sh
make lint        # ruff
make test        # unit and integration tests, real Postgres in a container
make e2e         # the compose stack, two gateway copies
make ui-e2e      # browser tests in Chrome
cd ui && npm test
```

CI runs lint, unit and integration tests, the UI checks and the compose tests
on every pull request. With Docker instead of Podman, add
`CONTAINER=docker` to the make commands.

## Rules that save time later

- **Never edit a migration that has run anywhere.** Add a new one in
  `src/mcpgw/db/migrations/versions/`. [Build log entry 22](docs/build-log.md)
  shows what breaks otherwise.
- **Every bug fix comes with a test** that fails without the fix.
- **Something failed in an interesting way?** Add an entry to
  [docs/build-log.md](docs/build-log.md): the symptom, the cause, the fix.
- **Never log arguments, results, tokens or keys.** The tests check this.
- Keep commits small, with messages like `fix(gateway): …` or `feat(ui): …`.
