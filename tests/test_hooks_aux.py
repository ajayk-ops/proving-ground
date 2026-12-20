"""PostToolUse formatter, SessionStart context and settings.json <-> hooks consistency."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HOOKS = REPO / ".claude" / "hooks"
SETTINGS = REPO / ".claude" / "settings.json"
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="fake ruff is a shell script")


def run_script(
    script: str, event: object, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(HOOKS / script)],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
        timeout=60,
        check=False,
    )


@pytest.fixture
def fake_ruff(tmp_path: Path) -> dict[str, str]:
    """A recording stand-in for ruff so the hook's behaviour is tested without ruff."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "ruff.log"
    script = bindir / "ruff"
    script.write_text(
        "#!/bin/sh\n"
        'echo "$@" >> "$FAKE_RUFF_LOG"\n'
        'if [ "$1" = "check" ] && [ -n "$FAKE_RUFF_FINDINGS" ]; then\n'
        '  echo "$FAKE_RUFF_FINDINGS"; exit 1\n'
        "fi\n"
        "exit 0\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return {"PATH": str(bindir), "FAKE_RUFF_LOG": str(log)}


@POSIX_ONLY
def test_formatter_runs_ruff_format_then_check_on_python_inside_project(
    tmp_path: Path, fake_ruff: dict[str, str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "mod.py"
    target.write_text("x=1\n")
    event = {"tool_name": "Write", "cwd": str(root), "tool_input": {"file_path": str(target)}}
    proc = run_script("format_python.py", event, {**fake_ruff, "CLAUDE_PROJECT_DIR": str(root)})
    assert proc.returncode == 0
    calls = Path(fake_ruff["FAKE_RUFF_LOG"]).read_text().splitlines()
    assert calls[0].startswith("format --quiet")
    assert calls[0].endswith("mod.py")
    assert calls[1].startswith("check --output-format concise")


@POSIX_ONLY
@pytest.mark.parametrize("name", ["notes.md", "data.yaml", "script.pyc", "Makefile"])
def test_formatter_ignores_non_python_files(
    tmp_path: Path, fake_ruff: dict[str, str], name: str
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / name).write_text("x")
    event = {"tool_name": "Edit", "tool_input": {"file_path": str(root / name)}}
    proc = run_script("format_python.py", event, {**fake_ruff, "CLAUDE_PROJECT_DIR": str(root)})
    assert proc.returncode == 0
    assert not Path(fake_ruff["FAKE_RUFF_LOG"]).exists()


@POSIX_ONLY
def test_formatter_never_touches_files_outside_the_project(
    tmp_path: Path, fake_ruff: dict[str, str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    stray = tmp_path / "stray.py"
    stray.write_text("x=1\n")
    event = {"tool_name": "Write", "tool_input": {"file_path": str(stray)}}
    run_script("format_python.py", event, {**fake_ruff, "CLAUDE_PROJECT_DIR": str(root)})
    assert not Path(fake_ruff["FAKE_RUFF_LOG"]).exists()


@POSIX_ONLY
def test_formatter_feeds_lint_findings_back_to_the_model(
    tmp_path: Path, fake_ruff: dict[str, str]
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "bad.py"
    target.write_text("import os\n")
    event = {"tool_name": "Write", "tool_input": {"file_path": str(target)}}
    env = {**fake_ruff, "CLAUDE_PROJECT_DIR": str(root), "FAKE_RUFF_FINDINGS": "bad.py:1:8: F401"}
    proc = run_script("format_python.py", event, env)
    assert proc.returncode == 2
    assert "F401" in proc.stderr


def test_formatter_is_advisory_and_never_blocks_on_its_own_errors() -> None:
    proc = subprocess.run(
        [sys.executable, str(HOOKS / "format_python.py")],
        input="not json",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0


@pytest.mark.skipif(shutil.which("ruff") is None, reason="ruff not installed")
def test_formatter_with_real_ruff_reformats_the_file(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "ugly.py"
    target.write_text("x   =   {'a':1}\n")
    event = {"tool_name": "Write", "tool_input": {"file_path": str(target)}}
    proc = run_script("format_python.py", event, {"CLAUDE_PROJECT_DIR": str(root)})
    assert proc.returncode == 0
    assert target.read_text() == 'x = {"a": 1}\n'


def test_session_context_states_invariants_and_reads_version_without_importing(
    tmp_path: Path,
) -> None:
    pkg = tmp_path / "src" / "pgctl"
    pkg.mkdir(parents=True)
    # If the hook imported this module the marker file would appear.
    marker = tmp_path / "imported"
    (pkg / "__init__.py").write_text(f'__version__ = "9.8.7"\nopen({str(marker)!r}, "w").close()\n')
    proc = run_script("session_context.py", {}, {"CLAUDE_PROJECT_DIR": str(tmp_path)})
    assert proc.returncode == 0
    assert "No evidence, no claim" in proc.stdout
    assert "untrusted DATA" in proc.stdout
    assert "9.8.7" in proc.stdout
    assert not marker.exists()


def test_session_context_survives_a_missing_package(tmp_path: Path) -> None:
    proc = run_script("session_context.py", {}, {"CLAUDE_PROJECT_DIR": str(tmp_path)})
    assert proc.returncode == 0
    assert "not found" in proc.stdout


# ------------------------------------------------------------ settings.json consistency


@pytest.fixture(scope="module")
def settings() -> dict:
    return json.loads(SETTINGS.read_text())


def _hook_commands(settings: dict) -> list[tuple[str, dict]]:
    return [
        (event, hook)
        for event, groups in settings["hooks"].items()
        for group in groups
        for hook in group["hooks"]
    ]


def test_every_configured_hook_script_exists_and_uses_exec_form(settings: dict) -> None:
    for event, hook in _hook_commands(settings):
        assert hook["type"] == "command", event
        assert hook["command"] == "python3", "exec form: no shell, no quoting pitfalls"
        (script,) = hook["args"]
        assert script.startswith("${CLAUDE_PROJECT_DIR}/.claude/hooks/")
        assert (REPO / script.removeprefix("${CLAUDE_PROJECT_DIR}/")).is_file(), script


def test_all_guard_hooks_block_on_failure_and_have_timeouts(settings: dict) -> None:
    for event, hook in _hook_commands(settings):
        assert 0 < hook["timeout"] <= 60, (event, hook)
        if event in ("PreToolUse", "UserPromptSubmit"):
            assert hook["onFailure"] == "block", (event, hook["args"])


def test_pretooluse_matchers_cover_every_file_tool_and_bash(settings: dict) -> None:
    matchers = {g["matcher"] for g in settings["hooks"]["PreToolUse"]}
    assert "Bash" in matchers
    file_matcher = next(m for m in matchers if m != "Bash")
    assert set(file_matcher.split("|")) >= {"Write", "Edit", "MultiEdit", "NotebookEdit", "Read"}


@pytest.mark.parametrize(
    "rule",
    [
        "Bash(terraform apply *)",
        "Bash(terraform destroy *)",
        "Bash(rm -rf *)",
        "Bash(git push --force *)",
        "Bash(git push -f *)",
        "Bash(curl *)",
        "Read(**/.env)",
        "Read(**/*.pem)",
        "Read(**/*.tfstate)",
        "Read(~/.ssh/**)",
    ],
)
def test_settings_deny_the_contracted_dangerous_actions(settings: dict, rule: str) -> None:
    assert rule in settings["permissions"]["deny"]


def test_settings_allow_list_is_least_privilege(settings: dict) -> None:
    allow = settings["permissions"]["allow"]
    deny = set(settings["permissions"]["deny"])
    assert "Bash(pgctl *)" in allow
    assert "Bash(make test)" in allow
    assert not set(allow) & deny, "an allow rule shadowed by a deny rule is dead config"
    assert "Bash" not in allow
    assert "Bash(*)" not in allow
    assert all(not a.startswith(("Write", "Edit")) for a in allow), "no blanket file writes"
    assert all(r.startswith(("Bash(", "mcp__pgctl__")) for r in allow), (
        "allow list is shell commands and our read-only MCP tools only"
    )
    assert settings["permissions"]["defaultMode"] == "default"
    assert settings["sandbox"]["enabled"] is True


def test_kubectl_and_helm_are_ask_not_allow(settings: dict) -> None:
    assert "Bash(kubectl *)" in settings["permissions"]["ask"]
    assert "Bash(helm *)" in settings["permissions"]["ask"]
    assert not any(
        a.startswith(("Bash(kubectl", "Bash(helm")) for a in settings["permissions"]["allow"]
    )
