#!/usr/bin/env bash
# Shared helpers, sourced by demo-kind.sh, gameday.sh and teardown.sh. Not meant to be run directly.
# shellcheck shell=bash

# Resolve the repo root from this file's location so scripts work from any cwd.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export REPO_ROOT

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit "${2:-2}"; }

# require_cmd NAME [HINT]: fail with a clear message instead of a mystery error three steps later.
require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "'$1' is required but not on PATH${2:+ ($2)}"
}

# safe_context KUBECTL: print the current kubectl context after checking it is safe to mutate.
# Fault injection and cluster setup must never reach a real cluster by accident, so the default is
# kind-only (context name kind-*). To target anything else, set GAMEDAY_ALLOW_CONTEXT to that exact
# context name; a different current context is still refused, so a stale override cannot redirect a run.
# Callers should pin every later kubectl call to the returned name with --context to avoid a race with
# someone switching contexts mid-run.
safe_context() {
  local kubectl="${1:-kubectl}" ctx
  ctx="$("${kubectl}" config current-context 2>/dev/null)" || die "cannot determine the current kubectl context"
  if [ -n "${GAMEDAY_ALLOW_CONTEXT:-}" ]; then
    [ "${ctx}" = "${GAMEDAY_ALLOW_CONTEXT}" ] ||
      die "refusing: current context '${ctx}' does not equal GAMEDAY_ALLOW_CONTEXT '${GAMEDAY_ALLOW_CONTEXT}'"
  else
    case "${ctx}" in
      kind-?*) ;;
      *) die "refusing to run against context '${ctx}': only kind clusters (kind-*) are allowed by default. To target another cluster on purpose, set GAMEDAY_ALLOW_CONTEXT='${ctx}' (exact name)." ;;
    esac
  fi
  printf '%s' "${ctx}"
}
