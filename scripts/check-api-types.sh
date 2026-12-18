#!/usr/bin/env bash
# Check that the UI's API types (ui/src/api/schema.d.ts) match the admin API.
#
# Builds the OpenAPI description in-process (scripts/dump_openapi.py, no server
# or database), runs the locked generator from ui/tools on it and compares the
# result with the committed file. Fails with the difference when they differ.
#
#   scripts/check-api-types.sh          check (CI)
#   scripts/check-api-types.sh --write  regenerate ui/src/api/schema.d.ts
set -euo pipefail

cd "$(dirname "$0")/.."
target=ui/src/api/schema.d.ts
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

uv run --locked python scripts/dump_openapi.py > "$work/openapi.json"
# The locked tools workspace; never `npx --yes`, which would fetch whatever is newest.
npm ci --prefix ui/tools --ignore-scripts --no-audit --no-fund --silent
npm exec --prefix ui/tools -- openapi-typescript "$work/openapi.json" -o "$work/schema.d.ts" --silent

if [[ "${1:-}" == "--write" ]]; then
  cp "$work/schema.d.ts" "$target"
  echo "Wrote $target"
elif ! diff -u "$target" "$work/schema.d.ts"; then
  echo >&2
  echo "$target doesn't match the API. Run scripts/check-api-types.sh --write and commit the result." >&2
  exit 1
else
  echo "$target matches the API."
fi
