#!/usr/bin/env python3
"""Security-policy linter for this repository's GitHub Actions workflows and composite action.

Why this exists: general linters (actionlint, zizmor, CodeQL) find *classes* of bugs; this script
enforces *this repository's* promises (docs/security/ci-hardening.md) so a pull request that quietly
loosens one of them turns CI red. It is deliberately small, dependency-light (PyYAML only) and
table-driven so each rule is readable and individually tested (tests/test_workflows.py).

Usage:
    python .github/scripts/check_workflows.py [PATH ...]

With no arguments it checks ``.github/workflows/*.yml`` and ``action.yml`` relative to the current
directory. Exit status: 0 clean, 1 violations found, 2 usage or parse error.

Rules (each violation prints ``path:line: CODE message``):
    PIN001  third-party ``uses:`` not pinned to a full 40-hex commit SHA (docker:// needs @sha256:)
    PIN002  pinned ``uses:`` without a trailing ``# vX.Y.Z`` comment naming the tag it resolves to
    PERM001 workflow has no top-level ``permissions``
    PERM002 top-level ``permissions`` grants write access
    TRIG001 pull_request_target / workflow_run workflow checks out PR-controlled code
    INJ001  attacker-influenced expression interpolated into ``run:`` / ``script:``
    SEC001  secret other than GITHUB_TOKEN referenced (policy: OIDC + GITHUB_TOKEN only)
    CHK001  actions/checkout without ``persist-credentials: false``
    HRD001  job does not start with step-security/harden-runner (egress-policy set)
    TMO001  job without ``timeout-minutes``
    CON001  workflow without ``concurrency``
    CACHE001 workflow does not set top-level ``cache-mode: none``
    CACHE002 actions/cache (or a setup-* ``cache:`` input) used
    RUN001  ``runs-on`` uses a floating ``*-latest`` image
    NET001  pipe-to-shell (``curl | sh``) in a run script
    CMD001  deprecated/unsafe workflow command (set-env, add-path, ACTIONS_ALLOW_UNSECURE_COMMANDS)
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# --- line-number aware YAML loading -------------------------------------------------------------


class _Str(str):
    """A string that remembers the 1-based source line it came from."""

    line: int = 0


class _Map(dict):
    """A mapping that remembers its own line and the line of each key."""

    line: int = 0
    key_lines: dict[Any, int]


class _Loader(yaml.SafeLoader):
    """SafeLoader (never the full loader: workflow files may come from a pull request)."""


def _construct_str(loader: _Loader, node: yaml.ScalarNode) -> _Str:
    value = _Str(loader.construct_scalar(node))
    value.line = node.start_mark.line + 1
    return value


def _construct_map(loader: _Loader, node: yaml.MappingNode) -> _Map:
    loader.flatten_mapping(node)
    result = _Map()
    result.line = node.start_mark.line + 1
    result.key_lines = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        result[key] = loader.construct_object(value_node, deep=True)
        result.key_lines[key] = key_node.start_mark.line + 1
    return result


_Loader.add_constructor("tag:yaml.org,2002:str", _construct_str)
_Loader.add_constructor("tag:yaml.org,2002:map", _construct_map)


def load_yaml(text: str) -> Any:
    """Parse YAML with line tracking. Raises yaml.YAMLError on malformed input."""
    return yaml.load(text, Loader=_Loader)  # noqa: S506 - _Loader derives from SafeLoader


# --- violations ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Violation:
    """One policy violation, printable as ``path:line: CODE message``."""

    path: str
    line: int
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.code} {self.message}"


# --- rule helpers -------------------------------------------------------------------------------

_SHA_REF = re.compile(r"^[\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40}$")
_DOCKER_DIGEST_REF = re.compile(r"^docker://\S+@sha256:[0-9a-f]{64}$")
_TAG_COMMENT = re.compile(r"#\s*v?\d+(?:\.\d+)*\S*")
_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
# Contexts an outside party can influence: event payload text, branch/tag names, dispatch inputs.
# (`github.event_name` is deliberately not matched: the trailing dot is required.)
_TAINTED = re.compile(
    r"\b(?:github\.event\.|github\.head_ref\b|github\.base_ref\b"
    r"|github\.ref_name\b|github\.ref\b|inputs\.)"
)
_PR_HEAD_REF = re.compile(
    r"github\.event\.pull_request\.head|github\.head_ref|workflow_run\.head"
    r"|github\.event\.pull_request\.merge"
)
_PIPE_TO_SHELL = re.compile(r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b")
_UNSAFE_COMMAND = re.compile(r"::set-env\b|::add-path\b|ACTIONS_ALLOW_UNSECURE_COMMANDS")
_SECRET_REF = re.compile(r"\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)")
_PRIVILEGED_TRIGGERS = {"pull_request_target", "workflow_run"}
_SCRIPT_ACTIONS = ("actions/github-script",)


def _steps(job: Any) -> list[Any]:
    steps = job.get("steps") if isinstance(job, dict) else None
    return steps if isinstance(steps, list) else []


def _triggers(workflow: dict[Any, Any]) -> set[str]:
    # YAML 1.1 turns the bare key `on` into boolean True; accept both spellings.
    raw = workflow.get("on", workflow.get(True))
    if isinstance(raw, str):
        return {raw}
    if isinstance(raw, list):
        return {str(item) for item in raw}
    if isinstance(raw, dict):
        return {str(key) for key in raw}
    return set()


def _uses_value(step: Any) -> _Str | None:
    value = step.get("uses") if isinstance(step, dict) else None
    return value if isinstance(value, str) else None


def _line_of(mapping: Any, key: str, default: int = 1) -> int:
    key_lines = getattr(mapping, "key_lines", {})
    return key_lines.get(key, getattr(mapping, "line", default))


def _walk_strings(node: Any) -> Iterator[str]:
    """Yield every string scalar below ``node`` (used for workflow-wide searches)."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _walk_strings(key)
            yield from _walk_strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_strings(item)


def _script_fields(step: Any) -> Iterator[_Str]:
    """The step fields whose content is executed as code (shell or JavaScript)."""
    if not isinstance(step, dict):
        return
    run = step.get("run")
    if isinstance(run, str):
        yield run
    uses = _uses_value(step) or ""
    if uses.startswith(_SCRIPT_ACTIONS):
        script = (step.get("with") or {}).get("script")
        if isinstance(script, str):
            yield script


# --- individual rules ---------------------------------------------------------------------------


def check_uses(path: str, text_lines: list[str], steps_or_jobs: list[Any]) -> list[Violation]:
    """PIN001 / PIN002 over every ``uses:`` (step level and reusable-workflow job level)."""
    found: list[Violation] = []
    for item in steps_or_jobs:
        ref = _uses_value(item)
        if ref is None:
            continue
        line = ref.line
        if ref.startswith("./"):
            continue  # local action in this repository: reviewed together with the caller
        pinned = bool(_SHA_REF.match(ref) or _DOCKER_DIGEST_REF.match(ref))
        if not pinned:
            found.append(
                Violation(path, line, "PIN001", f"`{ref}` is not pinned to a full commit SHA")
            )
            continue
        source = text_lines[line - 1] if 0 < line <= len(text_lines) else ""
        after = source.split(ref, 1)[1] if ref in source else ""
        if not _TAG_COMMENT.search(after):
            found.append(
                Violation(path, line, "PIN002", f"`{ref}` has no trailing `# vX.Y.Z` tag comment")
            )
    return found


def check_injection(path: str, steps: list[Any]) -> list[Violation]:
    """INJ001 / NET001 / CMD001 over code-bearing step fields."""
    found: list[Violation] = []
    for step in steps:
        for script in _script_fields(step):
            for match in _EXPRESSION.finditer(script):
                if _TAINTED.search(match.group(1)):
                    line = script.line + script[: match.start()].count("\n")
                    found.append(
                        Violation(
                            path,
                            line,
                            "INJ001",
                            f"`${{{{{match.group(1).strip()}}}}}` interpolated into a script; "
                            "pass it via `env:` and quote the variable",
                        )
                    )
            if _PIPE_TO_SHELL.search(script):
                found.append(
                    Violation(
                        path,
                        script.line,
                        "NET001",
                        "download piped straight into a shell; download, verify a checksum, run",
                    )
                )
            if _UNSAFE_COMMAND.search(script):
                found.append(
                    Violation(path, script.line, "CMD001", "deprecated or unsafe workflow command")
                )
    return found


def check_checkout(path: str, steps: list[Any], privileged: bool) -> list[Violation]:
    """CHK001, and TRIG001 for the privileged-trigger case."""
    found: list[Violation] = []
    for step in steps:
        uses = _uses_value(step) or ""
        if not uses.startswith("actions/checkout@"):
            continue
        options = step.get("with") if isinstance(step.get("with"), dict) else {}
        if options.get("persist-credentials") is not False:
            found.append(
                Violation(
                    path,
                    uses.line,
                    "CHK001",
                    "actions/checkout must set `persist-credentials: false`",
                )
            )
        ref_value = str(options.get("ref", ""))
        if str(options.get("allow-unsafe-pr-checkout", "")).lower() == "true":
            found.append(
                Violation(
                    path,
                    uses.line,
                    "TRIG001",
                    "`allow-unsafe-pr-checkout: true` re-enables the pwn-request pattern",
                )
            )
        elif privileged and _PR_HEAD_REF.search(ref_value):
            found.append(
                Violation(
                    path,
                    uses.line,
                    "TRIG001",
                    "privileged trigger checks out pull-request-controlled code",
                )
            )
    return found


def check_workflow(path: str, text: str) -> list[Violation]:
    """Run every workflow-level and job-level rule against one workflow file."""
    try:
        workflow = load_yaml(text)
    except yaml.YAMLError as exc:
        return [Violation(path, 1, "PARSE", f"not valid YAML: {exc}")]
    if not isinstance(workflow, dict):
        return [Violation(path, 1, "PARSE", "workflow is not a mapping")]

    lines = text.splitlines()
    found: list[Violation] = []
    jobs = workflow.get("jobs") if isinstance(workflow.get("jobs"), dict) else {}
    privileged = bool(_triggers(workflow) & _PRIVILEGED_TRIGGERS)

    # Workflow-level declarations ------------------------------------------------------------
    permissions = workflow.get("permissions")
    if "permissions" not in workflow:
        found.append(
            Violation(
                path,
                1,
                "PERM001",
                "no top-level `permissions:` (the default token is broader than needed)",
            )
        )
    elif permissions == "write-all" or (
        isinstance(permissions, dict) and "write" in permissions.values()
    ):
        found.append(
            Violation(
                path,
                _line_of(workflow, "permissions"),
                "PERM002",
                "top-level permissions grant write access; elevate per job",
            )
        )
    if "concurrency" not in workflow:
        found.append(Violation(path, 1, "CON001", "no `concurrency:` group"))
    if str(workflow.get("cache-mode")) != "none":
        found.append(
            Violation(
                path,
                1,
                "CACHE001",
                "set top-level `cache-mode: none` (this repo never uses the Actions cache)",
            )
        )

    # Job-level rules ------------------------------------------------------------------------
    all_steps: list[Any] = []
    for name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        steps = _steps(job)
        all_steps.extend(steps)
        found.extend(check_uses(path, lines, [job]))  # reusable-workflow calls
        runs_on = job.get("runs-on")
        if isinstance(runs_on, str) and runs_on.endswith("-latest"):
            found.append(
                Violation(
                    path,
                    runs_on.line,
                    "RUN001",
                    f"job `{name}` uses floating runner image `{runs_on}`; pin e.g. ubuntu-24.04",
                )
            )
        if not steps:
            continue  # job that only calls a reusable workflow
        if "timeout-minutes" not in job:
            found.append(
                Violation(
                    path, _line_of(job, "steps"), "TMO001", f"job `{name}` has no timeout-minutes"
                )
            )
        first = _uses_value(steps[0]) or ""
        first_with = steps[0].get("with") if isinstance(steps[0], dict) else None
        if not first.startswith("step-security/harden-runner@") or not (
            isinstance(first_with, dict) and first_with.get("egress-policy")
        ):
            found.append(
                Violation(
                    path,
                    _line_of(job, "steps"),
                    "HRD001",
                    f"job `{name}` must start with harden-runner and set egress-policy",
                )
            )

    found.extend(check_uses(path, lines, all_steps))
    found.extend(check_injection(path, all_steps))
    found.extend(check_checkout(path, all_steps, privileged))
    found.extend(_check_secrets_and_caches(path, workflow, all_steps))
    return sorted(found, key=lambda v: (v.line, v.code))


def _check_secrets_and_caches(
    path: str, workflow: dict[Any, Any], steps: list[Any]
) -> list[Violation]:
    found: list[Violation] = []
    for text in _walk_strings(workflow):
        for expression in _EXPRESSION.finditer(text):
            for match in _SECRET_REF.finditer(expression.group(1)):
                if match.group(1) == "GITHUB_TOKEN":
                    continue
                line = getattr(text, "line", 1)
                found.append(
                    Violation(
                        path,
                        line,
                        "SEC001",
                        f"`secrets.{match.group(1)}`: use OIDC or GITHUB_TOKEN, no stored secrets",
                    )
                )
    for step in steps:
        uses = _uses_value(step) or ""
        options = (
            step.get("with")
            if isinstance(step, dict) and isinstance(step.get("with"), dict)
            else {}
        )
        if uses.startswith("actions/cache") or (
            uses.startswith("actions/setup-") and options.get("cache")
        ):
            found.append(
                Violation(
                    path,
                    uses.line,
                    "CACHE002",
                    "Actions cache is not allowed (cache poisoning); use hash-locked installs",
                )
            )
    return found


def check_action(path: str, text: str) -> list[Violation]:
    """Rules that apply to a composite action (``action.yml``): pinning, injection, checkout."""
    try:
        action = load_yaml(text)
    except yaml.YAMLError as exc:
        return [Violation(path, 1, "PARSE", f"not valid YAML: {exc}")]
    runs = action.get("runs") if isinstance(action, dict) else None
    if not isinstance(runs, dict) or runs.get("using") != "composite":
        return []
    steps = _steps(runs)
    found = check_uses(path, text.splitlines(), steps)
    found += check_injection(path, steps)
    found += check_checkout(path, steps, privileged=False)
    found += _check_secrets_and_caches(path, action, steps)
    return sorted(found, key=lambda v: (v.line, v.code))


# --- entry points -------------------------------------------------------------------------------


def check_file(path: Path) -> list[Violation]:
    """Check one file; ``action.yml`` / ``action.yaml`` are treated as composite actions."""
    text = path.read_text(encoding="utf-8")
    if path.name in {"action.yml", "action.yaml"}:
        return check_action(str(path), text)
    return check_workflow(str(path), text)


def default_targets(root: Path) -> list[Path]:
    """Workflows plus the root composite action, if present."""
    targets = sorted((root / ".github" / "workflows").glob("*.y*ml"))
    for name in ("action.yml", "action.yaml"):
        if (root / name).is_file():
            targets.append(root / name)
    return targets


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    args = sys.argv[1:] if argv is None else argv
    targets = [Path(a) for a in args] or default_targets(Path.cwd())
    if not targets:
        print("no workflows found (run from the repository root)", file=sys.stderr)
        return 2
    violations: list[Violation] = []
    for target in targets:
        if not target.is_file():
            print(f"not a file: {target}", file=sys.stderr)
            return 2
        violations.extend(check_file(target))
    for violation in violations:
        print(violation)
    checked = ", ".join(t.name for t in targets)
    print(f"checked {len(targets)} file(s) [{checked}]: {len(violations)} violation(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
