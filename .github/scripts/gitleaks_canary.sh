#!/usr/bin/env bash
# Canary for .gitleaks.toml: proves the allowlist has not quietly become a blanket exemption.
#
# Builds a throwaway tree containing two fixtures that look like credentials:
#   tests/fixtures/leaked.txt   no marker      -> gitleaks MUST report it
#   tests/fixtures/allowed.txt  carries marker -> gitleaks MUST stay silent
# and asserts both. The values are derived from fixed seeds at run time (deterministic, so the canary
# cannot flake on a low-entropy draw) and are never stored as literals in the repository.
#
# Usage: gitleaks_canary.sh [path/to/.gitleaks.toml]   (gitleaks must be on PATH)
set -euo pipefail

config="${1:-.gitleaks.toml}"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

fake_secret() {
  python3 -c '
import base64, hashlib, sys
digest = hashlib.sha256(sys.argv[1].encode()).digest()
print(base64.b64encode(digest).decode().translate(str.maketrans("+/=", "aXb"))[:32])
' "$1"
}

mkdir -p "${work}/tests/fixtures"
printf 'api_key = "%s"\n' "$(fake_secret canary-leaked)" >"${work}/tests/fixtures/leaked.txt"
printf 'api_key = "%s"  # synthetic-not-a-secret\n' "$(fake_secret canary-allowed)" >"${work}/tests/fixtures/allowed.txt"
cp "${config}" "${work}/.gitleaks.toml"

# Scan from inside the throwaway tree so reported paths are repo-relative, exactly as in a real scan
# (the allowlist's `paths` are anchored regexes). gitleaks exits 1 when it finds something; the
# report is what we assert on.
(cd "${work}" && gitleaks dir --config .gitleaks.toml --no-banner --redact \
  --report-format json --report-path report.json .) || true

python3 - "${work}/report.json" <<'PY'
import json
import os
import sys

flagged = {os.path.basename(finding["File"]) for finding in json.load(open(sys.argv[1]))}
assert "leaked.txt" in flagged, "unmarked fixture secret was NOT detected: allowlist is too broad"
assert "allowed.txt" not in flagged, "marked fixture was not allowlisted: allowlist is broken"
print("allowlist canary ok; flagged:", sorted(flagged))
PY
