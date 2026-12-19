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

Images are published only when a version tag is pushed on a commit that is
already on main. Pull requests and pushes to main build both images for both
architectures and push nothing.

### Required repository settings (once, before the first tag)

For a tag push, GitHub runs the workflow file from the tagged commit. A tag
on an unmerged branch could therefore run a changed workflow that skips every
check in it, and its signature would still name `images.yml@refs/tags/v…`,
which is what users verify. These settings are what stop that, so set them up
before pushing any `v*` tag:

1. **Tag rulesets** (Settings, Rules, Rulesets, New ruleset, New tag
   ruleset). Make two, both with enforcement **Active** and target tags
   *Include by pattern* `v*`:
   - `release tags: who can create`: rule **Restrict creations**. Bypass list:
     **Repository admin** (add **Maintain** if other maintainers release).
   - `release tags: immutable`: rules **Restrict updates**, **Restrict
     deletions** and **Block force pushes**. Bypass list: empty, so no one can
     move or delete a published tag.

   Don't add the GitHub Actions app or a deploy key to either bypass list.
2. **The `release` environment** (Settings, Environments; create it if it
   isn't there, because a run creates it without any protection):
   - Deployment branches and tags: **Selected branches and tags**, with one
     rule: ref type **Tag**, pattern `v*`. No branch needs it: nothing on a
     branch publishes.
   - **Required reviewers**: the maintainers who may publish. Untick *Allow
     administrators to bypass configured protection rules*. Leave *Prevent
     self-review* off while there is one maintainer.
3. **Optional, after the first publish**: in each package's settings
   (`mcp-gateway` and `mcp-gateway-samples`), *Manage Actions access* should
   list only `alenjosesr/mcp-gateway`. GHCR limits pushes by repository, not by
   workflow or branch, so this keeps other repositories out but not other
   workflows in this one. Check the package's visibility is Public too.

What is left: anyone with write access can push a branch whose workflow has
`packages: write` and overwrite an image tag on ghcr.io. Such an image is
signed as `…@refs/heads/<branch>`, so the verify commands in README.md reject
it. Keep the list of people with write access short, and pull by digest.

### Steps

1. Set the version in `pyproject.toml` and `src/mcpgw/__init__.py` (for
   `v0.2.0`, write `0.2.0`; for `v0.2.0-rc.1`, write `0.2.0-rc.1`), run
   `uv lock`, and merge that to main with CI green.
2. Tag the merged commit on main and push the tag:
   ```sh
   git fetch origin && git tag -a v0.2.0 -m v0.2.0 origin/main && git push origin v0.2.0
   ```
3. The [image workflow](.github/workflows/images.yml) then:
   - builds `mcp-gateway` and `mcp-gateway-samples` for `linux/amd64` and
     `linux/arm64`, each on a native runner, and smoke-tests them; the build
     stops if `mcpgw --version` doesn't match the tag;
   - waits for a reviewer to approve the `release` environment;
   - stops unless the tagged commit is on main;
   - pushes both to `ghcr.io/alenjosesr/` as one multi-arch image each, tagged
     `v0.2.0`, `0.2.0`, `0.2` and `latest` (a pre-release gets only `v0.2.0-rc.1`
     and `0.2.0-rc.1`);
   - signs each by digest with cosign, keyless (GitHub OIDC);
   - attaches an SPDX SBOM per architecture as a signed cosign attestation;
   - records SLSA build provenance with `actions/attest`.

   README.md, "Verifying images", has the commands that check all three.

There is no manual run that publishes. If the publish job fails part way, use
*Re-run failed jobs* on that run: it runs the same commit and workflow file
again, with the same signing identity. A tag can't be moved, so a wrong
release is fixed with a new version. `latest` moves to whichever full release
is published last, even an older patch release, so check it after publishing
one.
