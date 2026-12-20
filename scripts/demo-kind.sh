#!/usr/bin/env bash
# Create a local kind cluster, build + load the shop-api image, install kube-prometheus-stack and
# Chaos Mesh with pinned chart versions, and deploy the `after` manifests.
#
# Usage: scripts/demo-kind.sh
# Env:   CLUSTER_NAME (proving-ground), KPS_CHART_VERSION, CHAOS_MESH_CHART_VERSION, SKIP_IMAGE_BUILD=1
#
# Not exercised by its author: no Docker daemon, kind, helm or kubectl were available when this was
# written. It was reviewed by hand and syntax-checked with `bash -n` only.
set -euo pipefail

# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

CLUSTER_NAME="${CLUSTER_NAME:-proving-ground}"
KIND_EXPECTED_VERSION="v0.33.0"
# kube-prometheus-stack 96.9.1 exists as a git tag in prometheus-community/helm-charts.
KPS_CHART_VERSION="${KPS_CHART_VERSION:-96.9.1}"
# Chaos Mesh 2.7.2: a release this script's author knows publishes a chart; newer v2.8.x tags exist upstream
# but their charts were not confirmed. Bump deliberately and re-run the game day.
CHAOS_MESH_CHART_VERSION="${CHAOS_MESH_CHART_VERSION:-2.7.2}"
IMAGE="ghcr.io/example-corp/shop-api:1.4.2"
AFTER="${REPO_ROOT}/examples/shop-api/after"

require_cmd docker "Docker with a running daemon"
require_cmd kind "https://kind.sigs.k8s.io, expected ${KIND_EXPECTED_VERSION}"
require_cmd kubectl
require_cmd helm "Helm 3"
docker info >/dev/null 2>&1 || die "Docker is installed but its daemon is not reachable"

kind_version="$(kind version 2>/dev/null || true)"
case "${kind_version}" in
  *"${KIND_EXPECTED_VERSION}"*) ;;
  *) log "warning: kind version is '${kind_version}', config was written for ${KIND_EXPECTED_VERSION}" ;;
esac

# kind cluster names are lowercase DNS-ish labels; refuse anything else before it reaches a command line.
case "${CLUSTER_NAME}" in
  [a-z0-9]*) ;;
  *) die "CLUSTER_NAME must start with a lowercase letter or digit" ;;
esac
case "${CLUSTER_NAME}" in
  *[!a-z0-9-]*) die "CLUSTER_NAME may contain only lowercase letters, digits and '-'" ;;
esac

# Read into a variable and use a here-string: `kind ... | grep -q` under pipefail can fail spuriously
# when grep exits early and kind gets SIGPIPE.
existing_clusters="$(kind get clusters 2>/dev/null || true)"
if grep -qx "${CLUSTER_NAME}" <<<"${existing_clusters}"; then
  log "kind cluster '${CLUSTER_NAME}' already exists, reusing it"
else
  log "creating kind cluster '${CLUSTER_NAME}' (1 control plane + 3 workers, zones a/b/c)"
  kind create cluster --name "${CLUSTER_NAME}" --config "${REPO_ROOT}/infra/kind/kind-config.yaml"
fi

# Everything below mutates the cluster, so pin it to the kind cluster this script manages. The current
# context is switched to it, verified, and every kubectl/helm call names it explicitly.
KCTX="kind-${CLUSTER_NAME}"
kubectl config use-context "${KCTX}" >/dev/null
[ "$(kubectl config current-context)" = "${KCTX}" ] || die "kubectl context is not ${KCTX}; refusing to deploy"
kc() { kubectl --context "${KCTX}" "$@"; }
hc() { helm --kube-context "${KCTX}" "$@"; }

if [ "${SKIP_IMAGE_BUILD:-0}" != "1" ]; then
  log "building ${IMAGE}"
  docker build --tag "${IMAGE}" "${REPO_ROOT}/apps/shop-api"
fi
log "loading ${IMAGE} into the cluster (kind nodes cannot pull a local image)"
kind load docker-image "${IMAGE}" --name "${CLUSTER_NAME}"

log "adding helm repositories"
hc repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update >/dev/null
hc repo add chaos-mesh https://charts.chaos-mesh.org --force-update >/dev/null
hc repo update >/dev/null

log "installing kube-prometheus-stack ${KPS_CHART_VERSION}"
hc upgrade --install kps prometheus-community/kube-prometheus-stack \
  --version "${KPS_CHART_VERSION}" \
  --namespace monitoring --create-namespace \
  --values "${REPO_ROOT}/infra/observability/kube-prometheus-stack-values.yaml" \
  --wait --timeout 10m

log "installing Chaos Mesh ${CHAOS_MESH_CHART_VERSION} (containerd runtime, no dashboard, 1 controller)"
hc upgrade --install chaos-mesh chaos-mesh/chaos-mesh \
  --version "${CHAOS_MESH_CHART_VERSION}" \
  --namespace chaos-mesh --create-namespace \
  --set chaosDaemon.runtime=containerd \
  --set chaosDaemon.socketPath=/run/containerd/containerd.sock \
  --set dashboard.create=false \
  --set controllerManager.replicaCount=1 \
  --wait --timeout 10m

log "deploying the 'after' manifests"
kc apply -f "${AFTER}/k8s/namespace.yaml"
kc apply -f "${REPO_ROOT}/infra/kind/orders-db-stub.yaml"
kc apply -f "${AFTER}/k8s/"
kc -n shop rollout status deployment/orders-db --timeout=180s
kc -n shop rollout status deployment/shop-api --timeout=180s

log "provisioning the Grafana dashboard"
kc apply -k "${REPO_ROOT}/infra/observability"

log "preparing the in-cluster load generator (namespace + script ConfigMap)"
kc apply -f "${REPO_ROOT}/infra/chaos/loadgen-namespace.yaml"
kc -n loadgen create configmap loadgen-script \
  --from-file=loadgen.py="${REPO_ROOT}/scripts/loadgen.py" \
  --dry-run=client -o yaml | kc apply -f -

log "pods by zone:"
kc -n shop get pods -o wide

cat >&2 <<MSG

Ready. Next:
  scripts/gameday.sh pod-kill            run one experiment and write a result JSON
  kubectl -n monitoring port-forward svc/kps-grafana 3000:80      dashboard: "shop-api SLO overview"
  kubectl -n monitoring port-forward svc/kps-prometheus 9090:9090
  scripts/teardown.sh                    delete the cluster
MSG
