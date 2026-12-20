#!/usr/bin/env bash
# Delete the local kind cluster created by demo-kind.sh. Touches only the cluster named by CLUSTER_NAME
# (default proving-ground); never any other kube context.
#
# Usage: scripts/teardown.sh
set -euo pipefail

# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

CLUSTER_NAME="${CLUSTER_NAME:-proving-ground}"

require_cmd kind

# Only a kind cluster with exactly this name is touched (kind never sees other kube contexts), and the
# here-string avoids a pipefail/SIGPIPE race between `kind` and `grep -q`.
existing_clusters="$(kind get clusters 2>/dev/null || true)"
if grep -qx "${CLUSTER_NAME}" <<<"${existing_clusters}"; then
  log "deleting kind cluster '${CLUSTER_NAME}'"
  kind delete cluster --name "${CLUSTER_NAME}"
else
  log "no kind cluster named '${CLUSTER_NAME}'; nothing to do"
fi
