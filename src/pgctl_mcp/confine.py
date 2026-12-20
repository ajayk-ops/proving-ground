"""Filesystem confinement for tool arguments (pure stdlib, no MCP SDK).

Threat: an MCP client (or the prompt-injected model driving it) passes a path argument
meant to make the server read outside the directory the operator allowed.  Defences:

* every path is resolved with ``os.path.realpath`` (collapses ``..`` and follows symlinks)
  *before* the containment check, so a symlink that points out of the root is rejected;
* containment uses ``commonpath`` on resolved paths, never a string prefix (``/data`` must not
  admit ``/data-evil``);
* the tree below an accepted directory is scanned without following links, and any symlink that
  resolves outside the root rejects the whole request: the engine walks directories itself and
  must never be handed a tree with an exit door in it;
* caps on file count, total bytes and path length bound the work a single call can cause.

Nothing here writes, spawns processes or touches the network.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

MAX_PATH_CHARS = 4096
MAX_TREE_FILES = 5_000
MAX_TREE_BYTES = 50_000_000
MAX_FILE_BYTES = 5_000_000
ROOT_ENV = "PG_MCP_ROOT"


class ConfinementError(ValueError):
    """A path argument was refused; the message is safe to show the caller."""


@dataclass(frozen=True)
class Root:
    """The single directory tree tools may read from (already resolved)."""

    path: str

    @classmethod
    def from_env(cls, explicit: str | None = None) -> Root:
        """Allowlisted root: explicit value, else ``PG_MCP_ROOT``, else the working directory."""
        raw = explicit or os.environ.get(ROOT_ENV) or os.getcwd()
        resolved = os.path.realpath(raw)
        if not os.path.isdir(resolved):
            raise ConfinementError(f"allowlisted root {raw!r} is not a directory")
        if resolved == os.path.dirname(resolved):
            raise ConfinementError("refusing to use the filesystem root as the allowlisted root")
        return cls(resolved)

    def contains(self, resolved: str) -> bool:
        """True if an already-resolved absolute path is the root or below it."""
        try:
            return os.path.commonpath([self.path, resolved]) == self.path
        except ValueError:  # different drives on Windows
            return False

    def resolve(self, user_path: str) -> str:
        """Resolve ``user_path`` (relative to the root, or absolute) and require containment."""
        if not isinstance(user_path, str) or not user_path.strip():
            raise ConfinementError("path must be a non-empty string")
        if "\x00" in user_path or len(user_path) > MAX_PATH_CHARS:
            raise ConfinementError("path contains a NUL byte or is too long")
        candidate = os.path.realpath(os.path.join(self.path, os.path.expanduser(user_path)))
        if not self.contains(candidate):
            # Do not echo the resolved target: that would let a caller probe the filesystem.
            raise ConfinementError("path resolves outside the allowlisted root")
        return candidate

    def resolve_dir(self, user_path: str) -> str:
        """Confined directory with a safe-to-walk tree beneath it."""
        resolved = self.resolve(user_path)
        if not os.path.isdir(resolved):
            raise ConfinementError("path is not a directory")
        self._check_tree(resolved)
        return resolved

    def resolve_file(self, user_path: str, max_bytes: int = MAX_FILE_BYTES) -> str:
        """Confined regular file no larger than ``max_bytes``."""
        resolved = self.resolve(user_path)
        if not os.path.isfile(resolved):
            raise ConfinementError("path is not a regular file")
        if os.path.getsize(resolved) > max_bytes:
            raise ConfinementError(f"file is larger than the {max_bytes}-byte limit")
        return resolved

    def read_text(self, user_path: str, max_bytes: int = MAX_FILE_BYTES) -> str:
        """Read a confined file as UTF-8 text."""
        try:
            return Path(self.resolve_file(user_path, max_bytes)).read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ConfinementError("file is not valid UTF-8 text") from exc

    def _check_tree(self, directory: str) -> None:
        files = 0
        total = 0
        for current, dirnames, filenames in os.walk(directory, followlinks=False):
            for name in [*dirnames, *filenames]:
                full = os.path.join(current, name)
                if os.path.islink(full) and not self.contains(os.path.realpath(full)):
                    raise ConfinementError(
                        "tree contains a symlink that points outside the allowlisted root"
                    )
            for name in filenames:
                files += 1
                if files > MAX_TREE_FILES:
                    raise ConfinementError(f"tree has more than {MAX_TREE_FILES} files")
                try:
                    total += os.lstat(os.path.join(current, name)).st_size
                except OSError:
                    continue
                if total > MAX_TREE_BYTES:
                    raise ConfinementError(f"tree is larger than {MAX_TREE_BYTES} bytes")
