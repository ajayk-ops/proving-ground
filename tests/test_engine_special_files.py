"""Special files (FIFOs, devices) must be rejected, never opened: opening a FIFO blocks forever."""

import os
import subprocess
import sys

import pytest

from pgctl.util import read_bounded

pytestmark = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs POSIX FIFOs")


def test_read_bounded_rejects_a_fifo_without_blocking(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="regular file"):
        read_bounded(str(fifo))


def test_cli_assess_on_a_fifo_fails_fast_with_input_error(tmp_path):
    fifo = tmp_path / "service.yaml"
    os.mkfifo(fifo)
    result = subprocess.run(
        [sys.executable, "-m", "pgctl", "assess", str(tmp_path), "--service", str(fifo)],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 2
    assert "Traceback" not in result.stderr
