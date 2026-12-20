"""Golden-file test: a fixed synthetic experiment must render to a byte-identical postmortem.

Regenerate after an intentional template change with ``PGCTL_UPDATE_GOLDEN=1 pytest
tests/test_postmortem_golden.py`` and review the diff like any other code change.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from pgctl import postmortem

GOLDEN_DIR = Path(__file__).parent / "test_postmortem_golden"


def test_render_matches_golden_file():
    experiment = json.loads((GOLDEN_DIR / "pod_kill_checkout.json").read_text(encoding="utf-8"))
    rendered = postmortem.render(postmortem.from_experiment(experiment))
    golden = GOLDEN_DIR / "pod_kill_checkout.md"
    if os.environ.get("PGCTL_UPDATE_GOLDEN") == "1":
        golden.write_text(rendered, encoding="utf-8")
    assert rendered == golden.read_text(encoding="utf-8")


def test_golden_postmortem_passes_its_own_linter():
    golden = (GOLDEN_DIR / "pod_kill_checkout.md").read_text(encoding="utf-8")
    assert postmortem.lint(golden) == []


def test_rendering_is_deterministic():
    experiment = json.loads((GOLDEN_DIR / "pod_kill_checkout.json").read_text(encoding="utf-8"))
    first = postmortem.render(postmortem.from_experiment(experiment))
    assert first == postmortem.render(postmortem.from_experiment(experiment))
