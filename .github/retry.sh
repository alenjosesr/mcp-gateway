#!/usr/bin/env bash
# Run a command, up to four times in about three minutes. For signing: it needs
# Sigstore's public servers, and one 502 from them failed the v2.0.0 release.
set -u
for wait in ${RETRY_WAITS:-15 45 120}; do
  "$@" && exit 0
  echo "::warning::'$1' failed; trying again in ${wait}s"
  sleep "$wait"
done
exec "$@"
