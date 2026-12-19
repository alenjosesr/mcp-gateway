# Everyday commands. Run `make help` for the list.
SHELL := /bin/bash
CONTAINER ?= podman
COMPOSE ?= $(CONTAINER) compose
# Image names; change them to build and test two versions side by side.
export MCPGW_IMAGE ?= localhost/mcp-gateway:dev
export MCPGW_SAMPLES_IMAGE ?= localhost/mcp-gateway-samples:dev
# Local manifest lists that `make image-multiarch` fills; never pushed.
MULTIARCH_IMAGE ?= localhost/mcp-gateway:multiarch
MULTIARCH_SAMPLES_IMAGE ?= localhost/mcp-gateway-samples:multiarch
DEMO_PORT ?= 8080
E2E_ENV := MCPGW_HTTP_PORT=18080 MCPGW_HTTP_PORT_2=18082 SAMPLE_TOKENS_PORT=19000 \
           SAMPLE_TICKETS_PORT=19001 SAMPLE_TEST_HOOKS=1 COMPOSE_PROJECT_NAME=mcpgw-e2e
UI_E2E_ENV := MCPGW_HTTP_PORT=28080 SAMPLE_TOKENS_PORT=29000 SAMPLE_TICKETS_PORT=29001 \
              SAMPLE_TEST_HOOKS=1 COMPOSE_PROJECT_NAME=mcpgw-ui-e2e

.PHONY: help install lint test ui api-types docs docs-dev image image-multiarch up demo down logs admin-link monitoring e2e up-e2e down-e2e ui-e2e release

help:  ## List the commands
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

install:  ## Install Python and UI dependencies
	uv sync
	cd ui && npm ci

lint:  ## Lint and check formatting
	uv run ruff check src samples scripts tests
	uv run ruff format --check src samples scripts tests

test:  ## Unit and integration tests (real Postgres in Podman, real servers, two copies)
	uv run pytest tests/unit tests/integration -q

ui:  ## Build the UI into src/mcpgw/ui_dist
	cd ui && npm run build

api-types:  ## Regenerate ui/src/api/schema.d.ts from the API (CI checks it matches)
	scripts/check-api-types.sh --write

docs:  ## Regenerate the docs reference and build the docs site into site/dist
	uv run python scripts/gen_docs_reference.py
	cd site && npm ci && npm run build

docs-dev:  ## Regenerate the docs reference and serve the docs site with live reload
	uv run python scripts/gen_docs_reference.py
	cd site && npm ci && npm run dev

image:  ## Build the gateway and samples images
	$(CONTAINER) build -f Containerfile -t $(MCPGW_IMAGE) --target runtime .
	$(CONTAINER) build -f Containerfile -t $(MCPGW_SAMPLES_IMAGE) --target samples .

image-multiarch:  ## Both images for amd64 and arm64 as local manifest lists (Podman; one arch emulated; no push)
	podman manifest rm $(MULTIARCH_IMAGE) 2>/dev/null || true
	podman build -f Containerfile --platform linux/amd64,linux/arm64 --manifest $(MULTIARCH_IMAGE) --target runtime .
	podman manifest rm $(MULTIARCH_SAMPLES_IMAGE) 2>/dev/null || true
	podman build -f Containerfile --platform linux/amd64,linux/arm64 --manifest $(MULTIARCH_SAMPLES_IMAGE) --target samples .

release:  ## Open the pull request for a release: make release VERSION=2.1.0
	@test -n "$(VERSION)" || { echo "Say which version: make release VERSION=2.1.0"; exit 1; }
	@test -z "$$(git status --porcelain)" || { echo "Commit or stash your changes first."; exit 1; }
	git fetch --quiet --tags origin
	@! git rev-parse -q --verify "refs/tags/v$(VERSION)" >/dev/null || { echo "v$(VERSION) is already tagged."; exit 1; }
	git switch --quiet --no-track -c "release/$(VERSION)" origin/main
	@uv run --quiet python scripts/release.py prepare "$(VERSION)" || { \
	  if [ -z "$$(git status --porcelain)" ]; then git switch --quiet - && git branch --quiet -d "release/$(VERSION)"; \
	  else echo "Nothing was committed. The edits so far are on release/$(VERSION)."; fi; exit 1; }
	git commit --quiet -am "chore(release): $(VERSION)"
	git push --quiet -u origin "release/$(VERSION)"
	gh pr create --base main --title "chore(release): $(VERSION)" --body "$$RELEASE_PR_BODY"

define RELEASE_PR_BODY
Sets the version to $(VERSION) and dates its changelog section. Made by `make release`.

After this merges with CI green, tag the merged commit:

    git fetch origin && git tag -a v$(VERSION) -m v$(VERSION) origin/main && git push origin v$(VERSION)

Then approve the `release` environment on the Images run. The images are published first, then the release page.
endef
export RELEASE_PR_BODY

up:  ## Start the local setup (gateway, Postgres, two sample servers)
	$(COMPOSE) up -d --build
	@echo "Open the admin link:"; sleep 3; $(COMPOSE) exec -T gateway mcpgw admin-link

demo: image  ## Start the local setup filled with sample servers, apps and calls (DEMO_PORT=8090 if 8080 is taken)
	MCPGW_HTTP_PORT=$(DEMO_PORT) $(COMPOSE) up -d --wait
	MCPGW_HTTP_PORT=$(DEMO_PORT) MCPGW_COMPOSE="$(COMPOSE)" \
	  uv run python scripts/seed_demo.py --url http://localhost:$(DEMO_PORT)
	MCPGW_HTTP_PORT=$(DEMO_PORT) $(COMPOSE) --profile demo up -d demo-traffic
	@echo "Demo traffic is running (calls every second or so). Stop everything with: make down"

monitoring:  ## Prometheus, Grafana (http://localhost:3000) and an OTel collector next to the running setup
	MCPGW_HTTP_PORT=$(DEMO_PORT) $(COMPOSE) --profile monitoring up -d --no-deps prometheus grafana otel-collector
	@echo "Grafana: http://localhost:3000 (the mcp-gateway dashboard)  Prometheus: http://localhost:9090"

down:  ## Stop the local setup, the demo traffic and monitoring (keeps data; add -v to the command to wipe it)
	$(COMPOSE) --profile demo --profile monitoring down

logs:  ## Follow the gateway logs
	$(COMPOSE) logs -f gateway

admin-link:  ## Print a new one-time admin link
	$(COMPOSE) exec -T gateway mcpgw admin-link

up-e2e: image  ## Start a separate stack for end-to-end tests (two gateway copies, test hooks)
	$(E2E_ENV) $(COMPOSE) --profile ha up -d --wait

down-e2e:  ## Remove the end-to-end stack and its data
	$(E2E_ENV) $(COMPOSE) --profile ha down -v

e2e: up-e2e  ## End-to-end tests against the compose stack, API and browser
	$(E2E_ENV) MCPGW_COMPOSE="$(COMPOSE)" uv run pytest tests/e2e -m e2e -q

ui-e2e: image  ## Browser tests (Playwright, installed Chrome) against a fresh compose stack, removed afterwards
	$(UI_E2E_ENV) $(COMPOSE) up -d --wait
	cd ui && E2E_BASE_URL=http://localhost:28080 \
	  E2E_TICKETS_CONTROL=http://127.0.0.1:29001/control \
	  E2E_ADMIN_LINK_CMD="env $(UI_E2E_ENV) $(COMPOSE) exec -T gateway mcpgw admin-link" \
	  npx playwright test; status=$$?; cd .. && $(UI_E2E_ENV) $(COMPOSE) down -v; exit $$status
