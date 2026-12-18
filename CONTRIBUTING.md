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

## Releasing

Images are published only when a version tag is pushed. Pull requests and
pushes to main build both images for both architectures and push nothing.

1. Set the version in `pyproject.toml` and `src/mcpgw/__init__.py` (for
   `v0.2.0`, write `0.2.0`; for `v0.2.0-rc.1`, write `0.2.0-rc.1`), run
   `uv lock`, and merge that to main with CI green.
2. Tag the merged commit and push the tag:
   ```sh
   git tag -a v0.2.0 -m v0.2.0 && git push origin v0.2.0
   ```
3. The [image workflow](.github/workflows/images.yml) then:
   - builds `mcp-gateway` and `mcp-gateway-samples` for `linux/amd64` and
     `linux/arm64`, each on a native runner, and smoke-tests them; the build
     stops if `mcpgw --version` doesn't match the tag;
   - pushes both to `ghcr.io/alenjosesr/` as one multi-arch image each, tagged
     `v0.2.0`, `0.2.0`, `0.2` and `latest` (a pre-release gets only `v0.2.0-rc.1`
     and `0.2.0-rc.1`);
   - signs each by digest with cosign, keyless (GitHub OIDC);
   - attaches an SPDX SBOM per architecture as a signed cosign attestation;
   - records SLSA build provenance with `actions/attest`.

   README.md, "Verifying images", has the commands that check all three.

The publish job runs in the `release` environment. Add required reviewers to
it (Settings, Environments) to make each publish wait for a maintainer's
click, and a tag ruleset to limit who can push `v*` tags. A maintainer can
publish an existing tag again with *Run workflow* on main and the tag in
`release_tag`. `latest` moves to whichever full release is published last,
even an older patch release, so check it after publishing one.
