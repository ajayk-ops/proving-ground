#!/usr/bin/env python3
"""PostToolUse hook (matcher: Write|Edit|MultiEdit): format Python files, report lint.

Unlike the guards this hook is advisory: it can only run after the edit happened, so any
failure of the hook itself is non-blocking.  Lint findings are fed back to the model via
stderr + exit 2 so it fixes them in the same turn.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from guardlib import project_root, read_event

TIMEOUT_SECONDS = 30


def _ruff_command() -> list[str] | None:
    exe = shutil.which("ruff")
    return [exe] if exe else None


def main() -> int:
    """Format the edited file with ruff; return 2 to hand lint findings back to Claude."""
    try:
        event = read_event()
    except (ValueError, OSError) as exc:
        print(f"format_python: ignoring unreadable event ({exc})", file=sys.stderr)
        return 0
    tool_input = event.get("tool_input")
    raw = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    ruff = _ruff_command()
    if not isinstance(raw, str) or not raw.endswith(".py") or ruff is None:
        return 0
    root = project_root(event)
    path = Path(os.path.realpath(raw))
    if not path.is_file() or root not in (str(path), *map(str, path.parents)):
        return 0
    try:
        subprocess.run(
            [*ruff, "format", "--quiet", str(path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            cwd=root,
        )
        lint = subprocess.run(
            [*ruff, "check", "--output-format", "concise", str(path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            cwd=root,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"format_python: ruff did not run ({type(exc).__name__})", file=sys.stderr)
        return 0
    if lint.returncode != 0 and lint.stdout.strip():
        print(
            f"ruff reports issues in {path.name} (file already formatted):\n{lint.stdout}",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
