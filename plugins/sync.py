#!/usr/bin/env python3
"""Keep ``plugins/sre-agent-kit`` in step with the repo-level ``.claude`` layer (stdlib only).

The repository's ``.claude/`` directory is the source of truth: it is what maintainers run and
what the tests exercise.  The plugin is a *generated copy* so other people can install the same
agents, skills, commands and guard hooks with ``/plugin install``.  Hand-edits to copied files
are overwritten; ``plugin.json`` and ``hooks/hooks.json`` are plugin-owned and never touched here.

    python plugins/sync.py            # write the copies
    python plugins/sync.py --check    # exit 1 on drift (used by tests and CI)

Only the guard hooks ship in the plugin.  ``session_context.py`` and ``format_python.py`` are
specific to this repository's layout and toolchain, so they stay repo-level.
"""

from __future__ import annotations

import argparse
import filecmp
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGIN = "sre-agent-kit"
SHIPPED_HOOK_SCRIPTS = (
    "guardlib.py",
    "shellparse.py",
    "bash_policy.py",
    "bash_guard.py",
    "path_guard.py",
    "prompt_guard.py",
)
# (source relative to repo root, destination relative to the plugin, "dir" mirrors a whole tree)
MIRRORS = (
    (".claude/agents", "agents"),
    (".claude/skills", "skills"),
    (".claude/commands", "commands"),
)
IGNORED = {"__pycache__", ".DS_Store"}


def _files(base: Path) -> dict[str, Path]:
    return {
        p.relative_to(base).as_posix(): p
        for p in sorted(base.rglob("*"))
        if p.is_file() and not (IGNORED & set(p.relative_to(base).parts)) and p.suffix != ".pyc"
    }


def expected_tree(repo: Path) -> dict[str, Path]:
    """Map of plugin-relative destination path -> source file in the repo."""
    mapping: dict[str, Path] = {}
    for src_rel, dest_rel in MIRRORS:
        for rel, path in _files(repo / src_rel).items():
            mapping[f"{dest_rel}/{rel}"] = path
    for script in SHIPPED_HOOK_SCRIPTS:
        mapping[f"hooks/{script}"] = repo / ".claude" / "hooks" / script
    return mapping


def managed_destinations(plugin: Path) -> dict[str, Path]:
    """Existing files in the plugin that this script owns (everything except plugin-owned files)."""
    owned = {}
    for rel, path in _files(plugin).items():
        if rel.startswith(("agents/", "skills/", "commands/")) or (
            rel.startswith("hooks/") and rel != "hooks/hooks.json"
        ):
            owned[rel] = path
    return owned


def drift(repo: Path = REPO) -> list[str]:
    """Human-readable differences between the repo layer and the plugin copy."""
    plugin = repo / "plugins" / PLUGIN
    wanted = expected_tree(repo)
    have = managed_destinations(plugin)
    problems = [f"missing in plugin: {rel}" for rel in sorted(wanted.keys() - have.keys())]
    problems += [
        f"stale in plugin (no source): {rel}" for rel in sorted(have.keys() - wanted.keys())
    ]
    problems += [
        f"differs from source: {rel}"
        for rel in sorted(wanted.keys() & have.keys())
        if not filecmp.cmp(wanted[rel], have[rel], shallow=False)
    ]
    return problems


def sync(repo: Path = REPO) -> list[str]:
    """Make the plugin copy match the repo; returns the list of paths written or removed."""
    plugin = repo / "plugins" / PLUGIN
    wanted = expected_tree(repo)
    changed: list[str] = []
    for rel, path in managed_destinations(plugin).items():
        if rel not in wanted:
            path.unlink()
            changed.append(f"removed {rel}")
    for rel, src in wanted.items():
        dest = plugin / rel
        if not dest.is_file() or not filecmp.cmp(src, dest, shallow=False):
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            changed.append(f"wrote {rel}")
    for directory in sorted((p for p in plugin.rglob("*") if p.is_dir()), reverse=True):
        if not any(directory.iterdir()):
            directory.rmdir()
    return changed


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; ``--check`` never writes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="exit 1 if the plugin copy has drifted"
    )
    args = parser.parse_args(argv)
    if args.check:
        problems = drift()
        for line in problems:
            print(line)
        if problems:
            print("plugin copy has drifted: run `python plugins/sync.py`", file=sys.stderr)
        return 1 if problems else 0
    for line in sync():
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
