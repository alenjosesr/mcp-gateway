# One image for amd64 and arm64, built in stages (ADR section 19):
#   ui       Node builds the React app
#   build    uv installs the exact, hashed Python dependencies
#   runtime  small Python image; runs as any non-root user with a read-only file system
#   samples  runtime plus the sample servers, for the local setup and tests only
#
# Build:  podman build -t mcp-gateway .
#         podman build --target samples -t mcp-gateway-samples .

# Base images are pinned by digest (multi-arch index) so a build can't silently change.
# node:24-alpine
FROM docker.io/library/node@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build -- --outDir /ui_dist --emptyOutDir

# python:3.13-slim
FROM docker.io/library/python@sha256:d7b6a37ac99f6b70421289ab39653d5afa3442dbf8da38fe9da1faed005561d8 AS build
# ghcr.io/astral-sh/uv:0.12
COPY --from=ghcr.io/astral-sh/uv@sha256:3af4716e991d6956a41e573eab705d0ee08500cd829ed30293eb8472f372c65a /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src/ src/
RUN uv sync --frozen --no-dev --no-editable

# python:3.13-slim
FROM docker.io/library/python@sha256:d7b6a37ac99f6b70421289ab39653d5afa3442dbf8da38fe9da1faed005561d8 AS runtime
LABEL org.opencontainers.image.title="mcp-gateway" \
      org.opencontainers.image.description="MCP registry and gateway" \
      org.opencontainers.image.licenses="Apache-2.0"
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MCPGW_ENCRYPTION_KEYS_FILE=/var/lib/mcpgw/keys/encryption.key
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=ui /ui_dist /app/.venv/lib/python3.13/site-packages/mcpgw/ui_dist
# OpenShift runs containers as a random user in group 0, so group 0 gets the
# owner's rights. The keys and metrics folders exist in the image so that a new
# named volume mounted there takes this ownership.
RUN mkdir -p /var/lib/mcpgw/keys /var/lib/mcpgw/metrics \
 && chown -R 1001:0 /var/lib/mcpgw \
 && chmod -R g=u /var/lib/mcpgw
USER 1001
EXPOSE 8080
ENTRYPOINT ["mcpgw"]
CMD ["serve"]

FROM runtime AS samples
COPY samples/ /app/samples/
ENTRYPOINT ["python"]
