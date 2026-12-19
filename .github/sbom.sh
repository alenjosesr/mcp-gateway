#!/usr/bin/env bash
# Write the SPDX SBOM of an image: .github/sbom.sh docker:IMAGE out.spdx.json
#
# Every package stays. syft's entry for each of the image's 20,000 or so files
# goes: they made the SBOM over 18 MB, and Sigstore's public log answered most
# of those with a 502. Build log entry 57.
set -euo pipefail
source=$1 out=$2 limit=10000000

syft scan "$source" -o "spdx-json=$out.full"
jq -c '
  (reduce (.files[]?.SPDXID) as $id ({}; .[$id] = true)) as $files
  | del(.files)
  | .relationships |= map(select(($files[.spdxElementId] or $files[.relatedSpdxElement]) | not))
  | .packages |= map(del(.hasFiles, .packageVerificationCode, .licenseInfoFromFiles)
                     | .filesAnalyzed = false)
' "$out.full" > "$out"

packages=$(jq '.packages | length' "$out")
size=$(wc -c < "$out" | tr -d ' ')
echo "SBOM of $source: $packages packages, $size bytes ($(wc -c < "$out.full" | tr -d ' ') with files)"
[ "$packages" -gt 50 ] || { echo "::error::the SBOM lists only $packages packages"; exit 1; }
[ "$size" -lt "$limit" ] || { echo "::error::the SBOM is $size bytes; keep it under $limit, because Sigstore's log refused ones of 18 MB"; exit 1; }
