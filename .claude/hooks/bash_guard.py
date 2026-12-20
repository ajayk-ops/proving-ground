#!/usr/bin/env python3
"""PreToolUse hook (matcher: Bash): enforce the shell-command policy.

Exit 0 = allow, exit 2 = block with the reason on stderr (Claude sees it and adapts).
Any internal error also exits 2: see guardlib.run_guard.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from bash_policy import evaluate_command
from guardlib import ALLOW, Decision, deny, run_guard


def evaluate(event: dict[str, Any]) -> Decision:
    """Evaluate one PreToolUse event; non-Bash events are not this hook's business."""
    if event.get("tool_name") != "Bash":
        return ALLOW
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        # A Bash call we cannot read is a Bash call we cannot approve.
        return deny("bash.malformed", "Bash tool_input.command missing or not a string")
    # Globs in the command are resolved against the directory the Bash tool runs in.
    cwd = event.get("cwd")
    if isinstance(cwd, str) and os.path.isdir(cwd):
        os.chdir(cwd)
    return evaluate_command(command)


if __name__ == "__main__":
    sys.exit(run_guard("bash_guard", evaluate))
