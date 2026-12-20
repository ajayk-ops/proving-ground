"""Shared plumbing for the Claude Code hook scripts in this directory (stdlib only).

Design stance: these hooks are *guardrails the model cannot talk its way past*, so the
plumbing is deliberately boring.  Two properties matter more than any individual rule:

1. Fail closed.  Claude Code treats any hook exit code other than 0 or 2 as a
   *non-blocking* error, so an unhandled exception (exit 1) would silently disable the
   guard.  ``run_guard`` therefore converts every failure (bad JSON, oversized input,
   a bug in a rule) into exit 2.
2. Fail loud.  A block always carries a rule id and a reason on stderr, which Claude
   Code feeds back to the model so it can pick a safe alternative instead of retrying.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

EXIT_ALLOW = 0
EXIT_BLOCK = 2
# A hook event is a few KB.  Anything near this limit is malformed or hostile.
MAX_EVENT_BYTES = 2_000_000
MAINTAINER_ENV = "PG_GUARD_MAINTAINER"
AUDIT_ENV = "PG_HOOK_AUDIT"


@dataclass(frozen=True)
class Decision:
    """Outcome of a guard evaluation."""

    allowed: bool
    rule: str = ""
    reason: str = ""


ALLOW = Decision(True)


def deny(rule: str, reason: str) -> Decision:
    """Build a blocking decision; ``rule`` is a stable id usable in tests and docs."""
    return Decision(False, rule, reason)


# Paths whose *contents* are credentials.  Reading them is blocked for the agent even
# when a prompt (or an injected README) asks nicely.  Example/template files are fine.
# Matching is case-insensitive: ``.ENV`` and ``.CLAUDE/hooks`` are the same files on the
# case-insensitive filesystems many developers use, and a spurious block on Linux is cheap.
# These are *denylists of known shapes*, not confinement: see ``path_guard`` for what is
# confined (writes, search roots) and what is not (single-file reads elsewhere).
_SECRET_PATH_SOURCES: tuple[str, ...] = (
    r"(^|/)\.env(\.(?!example$|sample$|template$)[^/]+)?$",
    r"\.(pem|key|p12|pfx|jks|keystore)$",
    r"(^|/)id_(rsa|dsa|ecdsa|ed25519)$",
    r"(^|/)\.(ssh|aws|gnupg|kube|azure|oci|password-store)(/|$)",
    r"(^|/)\.(netrc|npmrc|pypirc|git-credentials|pgpass|my\.cnf|s3cfg|boto)$",
    r"(^|/)\.(vault-token|terraformrc)$",
    r"(^|/)\.docker/config\.json$",
    # Per-tool config directories that hold CLI logins (gh, gcloud, podman, rclone ...).
    r"(^|/)\.config/(gh|gcloud|hub|doctl|op|rclone|glab-cli|heroku|netlify|stripe|containers)(/|$)",
    r"(^|/)\.config/git/credentials$",
    r"(^|/)\.(terraform\.d/credentials\.tfrc\.json|cargo/credentials(\.toml)?|gem/credentials)$",
    r"(^|/)\.m2/settings(-security)?\.xml$",
    r"(^|/)credentials\.tfrc\.json$",
    r"(^|/)\.local/share/(keyrings|gnome-keyring)(/|$)",
    r"(^|/)\.(mozilla|config/(google-chrome|chromium|BraveSoftware|microsoft-edge))(/|$)",
    # Shell and REPL history routinely contains pasted tokens and connection strings.
    r"(^|/)\.[A-Za-z0-9_]*history$",
    # Cloud key files and kubeconfigs wherever they were saved.
    r"(^|/)service[-_]?account[^/]*\.json$",
    r"(^|/)application_default_credentials\.json$",
    r"(^|/)client_secrets?[^/]*\.json$",
    r"(^|/)(kubeconfig|kube[-_]?config)(\.ya?ml|\.json)?$",
    r"\.kubeconfig$",
    r"(^|/)credentials(\.json)?$",
    r"(^|/)secrets?(/|$)",
    r"\.tfstate(\.backup)?$",
    r"\.tfvars$",
    r"^/proc/[^/]+/(environ|mem)$",
    r"^/etc/(shadow|gshadow|sudoers|passwd|master\.passwd)-?$",
    r"^/etc/sudoers\.d(/|$)",
    r"^/etc/ssh/ssh_host_[^/]*_key$",
)
SECRET_PATH_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE) for p in _SECRET_PATH_SOURCES
)

# Files that *are* the guardrails (or that register code to run).  An agent that can edit
# them can switch its own guardrails off, so writes need a human (or PG_GUARD_MAINTAINER=1
# set in the environment *before* Claude Code starts; a Bash tool subshell cannot set it).
PROTECTED_WRITE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(^|/)\.claude/hooks(/|$)",
        r"(^|/)\.claude/settings(\.local)?\.json$",
        r"(^|/)plugins/[^/]+/hooks(/|$)",
        r"(^|/)\.mcp\.json$",
        r"(^|/)\.git(/|$)",
    )
)

# High-signal credential shapes only (prefix-anchored, so ordinary prose does not match).
# Tests build matching strings at runtime so this repository never contains a token-like
# literal (and secret scanners stay quiet).
SECRET_CONTENT_PATTERNS: dict[str, re.Pattern[str]] = {
    "aws-access-key-id": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "github-token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "slack-token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    "private-key-block": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "anthropic-api-key": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"),
    "github-fine-grained-token": re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}"),
    "google-api-key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "google-oauth-token": re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}"),
    "gitlab-token": re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"),
    "stripe-live-key": re.compile(r"\b[sr]k_live_[0-9A-Za-z]{16,}"),
    "npm-token": re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"),
    "azure-storage-key": re.compile(r"AccountKey=[A-Za-z0-9+/]{40,}={0,2}"),
}


def is_secret_path(path: str) -> bool:
    """True when ``path`` (any separator style) names a credential-bearing file."""
    norm = path.replace("\\", "/")
    return any(p.search(norm) for p in SECRET_PATH_PATTERNS)


def is_protected_path(path: str) -> bool:
    """True when ``path`` is guardrail configuration that agents must not modify."""
    norm = path.replace("\\", "/")
    return any(p.search(norm) for p in PROTECTED_WRITE_PATTERNS)


def maintainer_override() -> bool:
    """Human-only escape hatch for editing the guardrails themselves."""
    return os.environ.get(MAINTAINER_ENV) == "1"


def find_secret_content(text: str) -> str | None:
    """Return the id of the first credential shape found in ``text``, else None."""
    for name, pattern in SECRET_CONTENT_PATTERNS.items():
        if pattern.search(text):
            return name
    return None


def read_event(stream: Any = None) -> dict[str, Any]:
    """Parse the hook event JSON from stdin, enforcing a size cap and an object shape."""
    stream = stream if stream is not None else sys.stdin
    raw = stream.read(MAX_EVENT_BYTES + 1)
    if len(raw) > MAX_EVENT_BYTES:
        raise ValueError("hook event exceeds size limit")
    event = json.loads(raw)
    if not isinstance(event, dict):
        raise ValueError("hook event is not a JSON object")
    return event


def project_root(event: dict[str, Any]) -> str:
    """Project root: Claude Code's env var wins, then the event cwd, then the process cwd."""
    return os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd())


def _audit(name: str, event: dict[str, Any], decision: Decision) -> None:
    """Append one JSON line per decision when PG_HOOK_AUDIT names a file (best effort)."""
    target = os.environ.get(AUDIT_ENV)
    if not target:
        return
    record = {
        "hook": name,
        "tool": event.get("tool_name"),
        "allowed": decision.allowed,
        "rule": decision.rule,
        "session": event.get("session_id"),
    }
    try:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
    except OSError:
        # Auditing must never be able to turn an allow into a crash (or vice versa).
        pass


def run_guard(name: str, evaluate: Callable[[dict[str, Any]], Decision]) -> int:
    """Entry-point wrapper: read the event, evaluate, translate to an exit code.

    Any exception is a block.  The broad ``except`` is intentional and is the whole
    point of this function.
    """
    try:
        event = read_event()
        decision = evaluate(event)
    except Exception as exc:
        print(
            f"{name}: BLOCKED (fail-closed): internal error {type(exc).__name__}: {exc}. "
            "Fix the hook or the event before retrying; the action was not performed.",
            file=sys.stderr,
        )
        return EXIT_BLOCK
    _audit(name, event, decision)
    if decision.allowed:
        return EXIT_ALLOW
    print(f"{name}: BLOCKED [{decision.rule}] {decision.reason}", file=sys.stderr)
    return EXIT_BLOCK
