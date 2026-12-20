#!/usr/bin/env python3
"""UserPromptSubmit hook: refuse prompts that contain what looks like a live credential.

A pasted token would be persisted in the session transcript and sent to the model
provider.  Blocking at submit time (exit 2 also erases the prompt from context) is
cheaper than rotating the credential afterwards.
"""

from __future__ import annotations

import sys
from typing import Any

from guardlib import ALLOW, Decision, deny, find_secret_content, run_guard


def evaluate(event: dict[str, Any]) -> Decision:
    """Block the prompt when it carries a credential-shaped string."""
    prompt = event.get("prompt")
    if not isinstance(prompt, str):
        return ALLOW
    if kind := find_secret_content(prompt):
        return deny(
            "prompt.secret",
            f"your prompt contains what looks like a {kind}. It was not sent. "
            "Remove or redact it (and rotate it if it was real).",
        )
    return ALLOW


if __name__ == "__main__":
    sys.exit(run_guard("prompt_guard", evaluate))
