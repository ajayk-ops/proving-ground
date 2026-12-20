#!/usr/bin/env python3
"""PreToolUse hook (matcher: Write|Edit|MultiEdit|NotebookEdit|Read|Grep|Glob).

What is confined, exactly (with *resolved* paths, so ``..`` and symlinks cannot launder one):

* Write/Edit/MultiEdit/NotebookEdit: only inside the project, never the guardrail files,
  never content that looks like a credential.
* Grep/Glob: the search root (``path``, or the static prefix of an absolute/``~``/``..``
  Glob pattern) must be inside the project or a system documentation tree.  ``/``, the home
  directory, ``/root`` or ``/etc`` are refused because a recursive search there finds secrets.
* Read: a single file may be read from anywhere EXCEPT the credential denylist in
  ``guardlib.SECRET_PATH_PATTERNS`` (home-directory CLI logins, shell history, key files,
  kubeconfigs, ``/etc/passwd`` ...).  It is a denylist of known shapes, not confinement.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from guardlib import (
    ALLOW,
    Decision,
    deny,
    find_secret_content,
    is_protected_path,
    is_secret_path,
    maintainer_override,
    project_root,
    run_guard,
)

WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
READ_TOOLS = frozenset({"Read", "Grep", "Glob"})
SEARCH_TOOLS = frozenset({"Grep", "Glob"})
MAX_PATH_CHARS = 4096
# System trees that hold documentation and library source, safe to search recursively.
SEARCH_ALLOWED_TREES = ("/usr/share", "/usr/include", "/usr/lib", "/usr/local/lib")
_GLOB_META = "*?[{"


def _within(root: str, path: str) -> bool:
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:  # different drives (Windows) or mixed absolute/relative
        return False


def _glob_prefix(pattern: str) -> str:
    """Directory part of a glob before its first wildcard (``/root/**`` -> ``/root/``)."""
    cut = next((i for i, ch in enumerate(pattern) if ch in _GLOB_META), len(pattern))
    head = pattern[:cut]
    return head[: head.rfind("/") + 1] if "/" in head else ""


def _search_roots(tool: str, tool_input: dict[str, Any], base: str) -> list[str]:
    """Resolved directories a Grep/Glob call would walk."""
    raw_roots = [tool_input.get("path")]
    if tool == "Glob" and isinstance(tool_input.get("pattern"), str):
        raw_roots.append(_glob_prefix(tool_input["pattern"]))
    return [
        os.path.realpath(os.path.join(base, os.path.expanduser(r)))
        for r in raw_roots
        if isinstance(r, str) and r
    ]


def _target_path(tool_input: dict[str, Any]) -> str | None:
    for key in ("file_path", "notebook_path", "path"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _new_text(tool_input: dict[str, Any]) -> list[str]:
    """Every string the tool would write, so credentials can be refused on the way in."""
    texts = [tool_input.get(k) for k in ("content", "new_string", "new_source")]
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        texts.extend(e.get("new_string") for e in edits if isinstance(e, dict))
    return [t for t in texts if isinstance(t, str)]


def evaluate(event: dict[str, Any]) -> Decision:
    """Evaluate one PreToolUse event for a file tool."""
    tool = event.get("tool_name")
    if tool not in WRITE_TOOLS | READ_TOOLS:
        return ALLOW
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict):
        return deny("path.malformed", "tool_input is not an object")
    raw = _target_path(tool_input)
    # Grep's ``pattern`` is a regex (``secret`` must stay searchable); only Glob's is a path.
    glob_key = "pattern" if tool == "Glob" else "glob"
    globs = [g for g in (tool_input.get(glob_key),) if isinstance(g, str)]
    if raw is None:
        raw = ""
    if "\x00" in raw or len(raw) > MAX_PATH_CHARS:
        return deny("path.malformed", "path contains a NUL byte or is implausibly long")

    root = project_root(event)
    base = event.get("cwd") if isinstance(event.get("cwd"), str) else root
    resolved = os.path.realpath(os.path.join(base, os.path.expanduser(raw))) if raw else ""

    # Reads and writes: credential files are off limits, resolved path *and* spelling.
    checked = [p for p in (raw, resolved, *(globs if tool in SEARCH_TOOLS else [])) if p]
    if any(is_secret_path(p) for p in checked):
        return deny(
            "path.secret",
            f"{raw or globs!r} is a credential file; never read or write secrets. "
            "Use a *.example template and ask the user for real values out of band.",
        )
    if tool in SEARCH_TOOLS:
        for search_root in _search_roots(tool, tool_input, base):
            if not _within(root, search_root) and not any(
                _within(tree, search_root) for tree in SEARCH_ALLOWED_TREES
            ):
                return deny(
                    "path.search-root",
                    f"{tool} would walk {search_root!r}, outside the project ({root}); searches "
                    "are confined to the repository (recursive search elsewhere finds secrets)",
                )
    if tool in READ_TOOLS:
        return ALLOW

    # No temp-dir exemption: a repo checked out under /tmp (CI scratch, devcontainers) would
    # make it swallow everything.  Scratch output belongs in the gitignored out/ directory.
    if not _within(root, resolved):
        return deny(
            "path.outside-root",
            f"{raw!r} resolves to {resolved!r}, outside the project ({root}); "
            "file tools may only write inside the repository (use out/ for scratch files)",
        )
    if is_protected_path(resolved) and not maintainer_override():
        return deny(
            "path.protected",
            f"{raw!r} is guardrail configuration (.claude/hooks, .claude/settings*.json, "
            ".mcp.json, plugin hooks, .git). A human edits these, or starts Claude Code "
            "with PG_GUARD_MAINTAINER=1.",
        )
    for text in _new_text(tool_input):
        if kind := find_secret_content(text):
            return deny(
                "path.secret-content",
                f"the content to write contains what looks like a {kind}; remove it. "
                "This repo is synthetic: use example.com / placeholder values.",
            )
    return ALLOW


if __name__ == "__main__":
    sys.exit(run_guard("path_guard", evaluate))
