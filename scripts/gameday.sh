#!/usr/bin/env bash
# Run ONE chaos experiment as a controlled game day and emit a result JSON.
#
# Usage: scripts/gameday.sh <experiment> [--duration SECONDS] [--rps N] [--out FILE]
#   experiment: pod-kill | pod-failure | network-delay | network-loss | cpu-stress
#
# Flow: verify steady state (baseline) -> inject -> poll Prometheus every 10s, abort automatically
# if the 1m error ratio crosses the experiment's abort threshold -> remove the fault -> measure the
# whole window -> write the result JSON (synthetic: false).
#
# Exit codes: 0 experiment completed (confirmed OR refuted: a refuted hypothesis is a finding, not a
# failure), 1 aborted by the safety threshold, 2 usage/prerequisite error, 3 baseline not in steady
# state so nothing was injected.
#
# Env: NAMESPACE (shop), PROM_NAMESPACE (monitoring), PROM_SERVICE (kps-prometheus),
#      BASELINE_SECONDS (60), COOLDOWN_SECONDS (30), POLL_SECONDS (10), KUBECTL (kubectl)
#      GAMEDAY_ALLOW_CONTEXT: exact kubectl context name to allow when it is not kind-* (default: kind-* only)
set -euo pipefail

# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

NAMESPACE="${NAMESPACE:-shop}"
PROM_NAMESPACE="${PROM_NAMESPACE:-monitoring}"
PROM_SERVICE="${PROM_SERVICE:-kps-prometheus}"
BASELINE_SECONDS="${BASELINE_SECONDS:-60}"
COOLDOWN_SECONDS="${COOLDOWN_SECONDS:-30}"
POLL_SECONDS="${POLL_SECONDS:-10}"
KUBECTL="${KUBECTL:-kubectl}"
TOOL="${REPO_ROOT}/scripts/gameday_tool.py"
SERVICE_FILE="${REPO_ROOT}/examples/shop-api/after/service.yaml"
EXP_DIR="${REPO_ROOT}/infra/chaos/experiments"

usage() {
  sed -n '2,16p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

is_uint() { case "$1" in '' | *[!0-9]*) return 1 ;; *) return 0 ;; esac; }

# ---- arguments ---------------------------------------------------------------------------------
[ $# -ge 1 ] || usage
EXPERIMENT="$1"
shift
DURATION=""
RPS=20
OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --duration) [ $# -ge 2 ] || usage; DURATION="$2"; shift 2 ;;
    --rps) [ $# -ge 2 ] || usage; RPS="$2"; shift 2 ;;
    --out) [ $# -ge 2 ] || usage; OUT="$2"; shift 2 ;;
    -h | --help) usage ;;
    *) die "unknown argument: $1" ;;
  esac
done

# Allow-list: the argument selects a manifest from a fixed set, it is never used as a path.
case "${EXPERIMENT}" in
  pod-kill) MANIFEST="${EXP_DIR}/pod-kill.yaml"; KIND_RES="schedule/shop-api-pod-kill" ;;
  pod-failure) MANIFEST="${EXP_DIR}/pod-failure.yaml"; KIND_RES="podchaos/shop-api-pod-failure" ;;
  network-delay) MANIFEST="${EXP_DIR}/network-delay.yaml"; KIND_RES="networkchaos/shop-api-orders-delay" ;;
  network-loss) MANIFEST="${EXP_DIR}/network-loss.yaml"; KIND_RES="networkchaos/shop-api-orders-loss" ;;
  cpu-stress) MANIFEST="${EXP_DIR}/cpu-stress.yaml"; KIND_RES="stresschaos/shop-api-cpu-stress" ;;
  *) die "unknown experiment '${EXPERIMENT}' (pod-kill|pod-failure|network-delay|network-loss|cpu-stress)" ;;
esac
for v in "${BASELINE_SECONDS}" "${COOLDOWN_SECONDS}" "${POLL_SECONDS}" "${RPS}"; do
  is_uint "$v" || die "numeric option expected, got '$v'"
done

require_cmd "${KUBECTL}"
require_cmd python3
python3 -c 'import yaml' 2>/dev/null || die "PyYAML is required (pip install pyyaml)"

# Refuse anything but a kind cluster (or an explicitly allowed context) BEFORE any mutating call.
CONTEXT="$(safe_context "${KUBECTL}")"
kc() { "${KUBECTL}" --context "${CONTEXT}" "$@"; }
log "kubectl context: ${CONTEXT}"

SLO="$(python3 "${TOOL}" meta "${MANIFEST}" slo)"
ABORT_RATIO="$(python3 "${TOOL}" meta "${MANIFEST}" abort-error-ratio)"
[ -n "${DURATION}" ] || DURATION="$(python3 "${TOOL}" meta "${MANIFEST}" default-duration-seconds)"
is_uint "${DURATION}" || die "--duration must be a whole number of seconds"
[ "${DURATION}" -ge 5 ] && [ "${DURATION}" -le 3600 ] || die "--duration must be between 5 and 3600 seconds"
[ "${RPS}" -ge 1 ] && [ "${RPS}" -le 500 ] || die "--rps must be between 1 and 500"
BUDGET_RATIO="$(python3 "${TOOL}" budget "${SERVICE_FILE}" "${SLO}")"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
[ -n "${OUT}" ] || OUT="${REPO_ROOT}/out/gameday/${EXPERIMENT}-${STAMP}.json"
mkdir -p "$(dirname "${OUT}")"
OBS_FILE="$(mktemp)"

# ---- cluster / Prometheus helpers ------------------------------------------------------------------
prom_query() { # $1 = PromQL -> prints the Prometheus JSON response
  local enc
  enc="$(python3 "${TOOL}" urlencode "$1")"
  kc get --raw \
    "/api/v1/namespaces/${PROM_NAMESPACE}/services/${PROM_SERVICE}:9090/proxy/api/v1/query?query=${enc}"
}

sli_ratio() { # $1 = window like 60s -> prints the SLO's error ratio over that window, or nan
  local q resp
  q="$(python3 "${TOOL}" query "${SERVICE_FILE}" "${SLO}" "$1")"
  # An unreachable Prometheus is "no data" (nan), not a script crash: callers decide what blindness means.
  resp="$(prom_query "${q}" 2>/dev/null)" || { echo nan; return 0; }
  printf '%s' "${resp}" | python3 "${TOOL}" scalar
}

observe() { python3 "${TOOL}" obs "${OBS_FILE}" "$1"; log "$1"; }

CHAOS_APPLIED=0
cleanup() {
  # Always leave the cluster clean, even on Ctrl-C or error: a forgotten fault is the worst failure mode.
  if [ "${CHAOS_APPLIED}" = "1" ]; then
    kc -n "${NAMESPACE}" delete "${KIND_RES}" --ignore-not-found --wait=false >/dev/null 2>&1 || true
  fi
  kc -n loadgen delete job loadgen --ignore-not-found --wait=false >/dev/null 2>&1 || true
  rm -f "${OBS_FILE}"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# ---- preflight ------------------------------------------------------------------------------------------
kc cluster-info >/dev/null 2>&1 || die "cannot reach a cluster (run scripts/demo-kind.sh first)"
kc get crd podchaos.chaos-mesh.org >/dev/null 2>&1 || die "Chaos Mesh CRDs not found (run scripts/demo-kind.sh)"
kc -n "${NAMESPACE}" get deployment shop-api >/dev/null 2>&1 || die "deployment shop-api not found in '${NAMESPACE}'"
kc -n loadgen get configmap loadgen-script >/dev/null 2>&1 || die "loadgen-script ConfigMap missing (run scripts/demo-kind.sh)"

# ---- load -------------------------------------------------------------------------------------------------------
LOAD_SECONDS=$((BASELINE_SECONDS + DURATION + COOLDOWN_SECONDS + 60))
kc -n loadgen delete job loadgen --ignore-not-found >/dev/null
sed -e "s/\"__RPS__\"/\"${RPS}\"/" -e "s/\"__DURATION_SECONDS__\"/\"${LOAD_SECONDS}\"/" \
  "${REPO_ROOT}/infra/chaos/loadgen-job.yaml" | kc apply -f - >/dev/null
observe "load started: ${RPS} rps for up to ${LOAD_SECONDS}s"

# ---- 1. steady state ------------------------------------------------------------------------------------------------
log "baseline: waiting ${BASELINE_SECONDS}s to confirm steady state (${SLO} error ratio must be <= ${BUDGET_RATIO})"
sleep "${BASELINE_SECONDS}"
BASELINE="$(sli_ratio "${BASELINE_SECONDS}s")"
if [ "${BASELINE}" = "nan" ]; then
  observe "baseline has no data: refusing to inject without a measured steady state"
  exit 3
fi
if python3 "${TOOL}" exceeds "${BASELINE}" "${BUDGET_RATIO}"; then
  observe "baseline error ratio ${BASELINE} exceeds budget ratio ${BUDGET_RATIO}: system not in steady state, nothing injected"
  exit 3
fi
observe "steady state confirmed: ${SLO} error ratio ${BASELINE}"

# ---- 2. inject ---------------------------------------------------------------------------------------------------------------
STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
START_EPOCH="$(date -u +%s)"
CHAOS_APPLIED=1
kc apply -f "${MANIFEST}" >/dev/null
observe "fault injected: ${EXPERIMENT} (abort if 1m ratio > ${ABORT_RATIO})"

# ---- 3. watch + abort --------------------------------------------------------------------------------------------------------------
ABORTED=0
PEAK="nan"
BLIND_POLLS=0
END_EPOCH=$((START_EPOCH + DURATION))
while [ "$(date -u +%s)" -lt "${END_EPOCH}" ]; do
  sleep "${POLL_SECONDS}"
  CURRENT="$(sli_ratio 60s)"
  PEAK="$(python3 "${TOOL}" max "${PEAK}" "${CURRENT}")"
  if python3 "${TOOL}" exceeds "${CURRENT}" "${ABORT_RATIO}"; then
    ABORTED=1
    observe "ABORT: 1m ${SLO} error ratio ${CURRENT} exceeded ${ABORT_RATIO}; removing fault"
    break
  fi
  # Fail safe: injecting a fault while unable to see its effect is not an experiment, it is an outage.
  if [ "${CURRENT}" = "nan" ]; then BLIND_POLLS=$((BLIND_POLLS + 1)); else BLIND_POLLS=0; fi
  if [ "${BLIND_POLLS}" -ge 3 ]; then
    ABORTED=1
    observe "ABORT: no measurement for ${BLIND_POLLS} consecutive polls; removing fault"
    break
  fi
done

# ---- 4. remove the fault, measure the window --------------------------------------------------------------------------------
kc -n "${NAMESPACE}" delete "${KIND_RES}" --ignore-not-found >/dev/null
CHAOS_APPLIED=0
ENDED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
ELAPSED=$(($(date -u +%s) - START_EPOCH))
[ "${ELAPSED}" -ge 1 ] || ELAPSED=1
observe "fault removed after ${ELAPSED}s"
WINDOW_RATIO="$(sli_ratio "${ELAPSED}s")"

# ---- 5. recovery ----------------------------------------------------------------------------------------------------------------------
log "cooldown: ${COOLDOWN_SECONDS}s to observe recovery"
sleep "${COOLDOWN_SECONDS}"
observe "after cooldown, 60s ${SLO} error ratio is $(sli_ratio 60s)"

# ---- 6. result ------------------------------------------------------------------------------------------------------------------------------
ABORT_FLAG=()
[ "${ABORTED}" = "1" ] && ABORT_FLAG=(--aborted)
python3 "${TOOL}" result \
  --manifest "${MANIFEST}" \
  --service-file "${SERVICE_FILE}" \
  --started "${STARTED}" --ended "${ENDED}" \
  --duration-seconds "${ELAPSED}" \
  --window-error-ratio "${WINDOW_RATIO}" \
  --peak-error-ratio "${PEAK}" \
  --observations "${OBS_FILE}" \
  ${ABORT_FLAG[@]+"${ABORT_FLAG[@]}"} >"${OUT}"
log "result written to ${OUT}"
python3 - "${OUT}" <<'PY'
import json, sys
r = json.load(open(sys.argv[1], encoding="utf-8"))
print(f"outcome: {r['outcome']}  peak_error_ratio: {r['impact']['peak_error_ratio']}  "
      f"budget_consumed_pct: {r['impact']['slo_budget_consumed_pct']}")
PY
[ "${ABORTED}" = "0" ] || exit 1
