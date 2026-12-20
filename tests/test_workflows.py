"""Tests for the CI security policy: workflow linter, gate summary script and repo files.

Two kinds of test live here on purpose:

* *Policy tests* run the real linter over the real workflows, so loosening a control in a pull
  request fails the build.
* *Mutation tests* feed the linter deliberately bad workflows, so the linter itself cannot silently
  stop detecting a class of problem (a linter that always says "fine" is worse than none).

Nothing here needs network access or the GitHub API.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / ".github" / "scripts"
WORKFLOWS = REPO / ".github" / "workflows"
SHA_USES = re.compile(r"^\s*-?\s*uses:\s*([\w./-]+@[0-9a-f]{40})\s+#\s*v\d+(?:\.\d+)*\s*$")


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses with postponed annotations look the module up here
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def checker() -> ModuleType:
    return _load("check_workflows")


@pytest.fixture(scope="module")
def summary() -> ModuleType:
    return _load("gate_summary")


# --- policy tests over the real repository -------------------------------------------------------


def test_expected_workflows_exist() -> None:
    names = {p.name for p in WORKFLOWS.glob("*.yml")}
    assert {
        "ci.yml",
        "security.yml",
        "release.yml",
        "pages.yml",
        "e2e-kind.yml",
        "claude-review.yml",
        "scorecard.yml",
    } <= names


def test_repository_workflows_satisfy_policy(checker: ModuleType) -> None:
    targets = checker.default_targets(REPO)
    assert len(targets) >= 8, "workflows plus the root composite action should all be checked"
    violations = [str(v) for target in targets for v in checker.check_file(target)]
    assert violations == []


def test_every_third_party_use_is_sha_pinned_with_tag_comment() -> None:
    files = [*WORKFLOWS.glob("*.yml"), REPO / "action.yml"]
    checked = 0
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if re.match(r"^\s*-?\s*uses:\s", line) and "uses: ./" not in line:
                assert SHA_USES.match(line), f"{path.name}:{number}: {line.strip()}"
                checked += 1
    assert checked >= 30


def test_lock_files_pin_every_requirement_with_hashes() -> None:
    locks = sorted((REPO / ".github" / "requirements").glob("*.txt"))
    assert {p.name for p in locks} >= {"ci-tools.txt", "ci-checkov.txt", "runtime.txt"}
    for lock in locks:
        lines = lock.read_text(encoding="utf-8").splitlines()
        pins = [i for i, line in enumerate(lines) if re.match(r"^[A-Za-z0-9_.\-\[\]]+==", line)]
        assert pins, lock.name
        for i in pins:
            assert lines[i].endswith("\\"), f"{lock.name}: {lines[i]} has no hashes"
            assert lines[i + 1].strip().startswith("--hash=sha256:"), f"{lock.name}: {lines[i]}"


def test_dependabot_covers_every_ecosystem_weekly() -> None:
    config = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    updates = config["updates"]
    assert {u["package-ecosystem"] for u in updates} >= {
        "pip",
        "github-actions",
        "docker",
        "terraform",
    }
    assert all(u["schedule"]["interval"] == "weekly" for u in updates)
    assert all(u["cooldown"]["default-days"] >= 7 for u in updates)


def test_runtime_dependencies_are_minimal() -> None:
    """ADR-005: one runtime dependency. A second one must come with an ADR and a docs update."""
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r"^dependencies\s*=\s*\[(.*?)\]", text, re.M | re.S)
    assert match is not None
    names = [
        re.split(r"[<>=!~\[ ]", item.strip(" \"'"))[0].lower()
        for item in match.group(1).split(",")
        if item.strip()
    ]
    assert names == ["pyyaml"]


def test_pre_commit_revs_are_full_commit_shas() -> None:
    config = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    remote = [r for r in config["repos"] if r["repo"] != "local"]
    assert remote
    for repo in remote:
        assert re.fullmatch(r"[0-9a-f]{40}", repo["rev"]), repo["repo"]


def test_claude_review_is_off_by_default_and_trust_gated() -> None:
    text = (WORKFLOWS / "claude-review.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    condition = workflow["jobs"]["review"]["if"]
    assert "vars.CLAUDE_REVIEW_ENABLED == 'true'" in condition
    assert "author_association" in condition
    assert not {"pull_request_target", "workflow_run"} & set(workflow[True]), (
        "no privileged triggers"
    )
    assert "anthropic_api_key" not in json.dumps(workflow["jobs"]), "keyless (federation)"
    steps = workflow["jobs"]["review"]["steps"]
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert "default_branch" in checkout["with"]["ref"], "must never check out the PR head"


def test_release_pypi_job_is_gated_and_token_free() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
    pypi = workflow["jobs"]["pypi"]
    assert "vars.PYPI_PUBLISH" in pypi["if"]
    assert pypi["permissions"] == {"id-token": "write"}
    assert "password" not in json.dumps(pypi).lower()


def test_e2e_workflow_states_it_has_not_run() -> None:
    header = (WORKFLOWS / "e2e-kind.yml").read_text(encoding="utf-8").split("name:")[0]
    assert "NOT EXECUTED YET" in header


def test_composite_action_declares_the_documented_interface() -> None:
    action = yaml.safe_load((REPO / "action.yml").read_text(encoding="utf-8"))
    assert action["runs"]["using"] == "composite"
    assert set(action["inputs"]) >= {
        "path",
        "service-file",
        "fail-under",
        "fail-on",
        "min-coverage",
        "sarif-output",
        "comment",
    }
    assert set(action["outputs"]) >= {"score", "grade", "coverage"}


def test_gitleaks_allowlist_demands_path_and_marker() -> None:
    text = (REPO / ".gitleaks.toml").read_text(encoding="utf-8")
    assert 'condition = "AND"' in text
    assert "targetRules" in text, "without targetRules gitleaks ignores the AND condition"
    assert "synthetic" in text


@pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks binary not installed")
def test_gitleaks_canary_passes_and_detects_a_broken_allowlist(tmp_path: Path) -> None:
    script = SCRIPTS / "gitleaks_canary.sh"
    good = subprocess.run(  # noqa: S603
        ["bash", str(script), str(REPO / ".gitleaks.toml")],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    assert good.returncode == 0, good.stderr
    broken = tmp_path / "broken.toml"
    broken.write_text("[extend]\nuseDefault = true\n", encoding="utf-8")
    bad = subprocess.run(  # noqa: S603
        ["bash", str(script), str(broken)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0


# --- mutation tests: the linter must catch each class of problem ---------------------------------

SHA = "a" * 40
GOOD = f"""\
name: t
on: [push]
permissions: {{}}
cache-mode: none
concurrency:
  group: t
jobs:
  j:
    runs-on: ubuntu-24.04
    timeout-minutes: 5
    steps:
      - uses: step-security/harden-runner@{SHA} # v2.0.0
        with:
          egress-policy: audit
      - uses: actions/checkout@{SHA} # v7.0.1
        with:
          persist-credentials: false
      - run: echo hello
"""

MUTATIONS = [
    ("PIN001", lambda t: t.replace(f"actions/checkout@{SHA} # v7.0.1", "actions/checkout@v4")),
    ("PIN001", lambda t: t.replace(f"actions/checkout@{SHA}", "actions/checkout@main")),
    ("PIN002", lambda t: t.replace(f"actions/checkout@{SHA} # v7.0.1", f"actions/checkout@{SHA}")),
    ("PERM001", lambda t: t.replace("permissions: {}\n", "")),
    ("PERM002", lambda t: t.replace("permissions: {}", "permissions:\n  contents: write")),
    ("PERM002", lambda t: t.replace("permissions: {}", "permissions: write-all")),
    ("CON001", lambda t: t.replace("concurrency:\n  group: t\n", "")),
    ("CACHE001", lambda t: t.replace("cache-mode: none\n", "")),
    ("TMO001", lambda t: t.replace("    timeout-minutes: 5\n", "")),
    ("RUN001", lambda t: t.replace("ubuntu-24.04", "ubuntu-latest")),
    ("CHK001", lambda t: t.replace("          persist-credentials: false\n", "")),
    ("HRD001", lambda t: t.replace("        with:\n          egress-policy: audit\n", "")),
    (
        "INJ001",
        lambda t: t.replace("echo hello", "echo ${{ github.event.pull_request.title }}"),
    ),
    ("INJ001", lambda t: t.replace("echo hello", "echo ${{ github.head_ref }}")),
    ("INJ001", lambda t: t.replace("echo hello", "echo ${{ inputs.name }}")),
    (
        "NET001",
        lambda t: t.replace("echo hello", "curl -fsSL https://example.com/i.sh | sudo bash"),
    ),
    ("CMD001", lambda t: t.replace("echo hello", "echo '::set-env name=A::b'")),
    ("SEC001", lambda t: t.replace("echo hello", "echo ${{ secrets.DEPLOY_KEY }}")),
    (
        "CACHE002",
        lambda t: t.replace(
            "      - run: echo hello", f"      - uses: actions/cache@{SHA} # v4.0.0"
        ),
    ),
    (
        "TRIG001",
        lambda t: t.replace("on: [push]", "on: [pull_request_target]").replace(
            "persist-credentials: false",
            "persist-credentials: false\n          ref: ${{ github.event.pull_request.head.sha }}",
        ),
    ),
    (
        "TRIG001",
        lambda t: t.replace(
            "persist-credentials: false",
            "persist-credentials: false\n          allow-unsafe-pr-checkout: true",
        ),
    ),
]


def test_good_workflow_template_is_clean(checker: ModuleType) -> None:
    assert checker.check_workflow("good.yml", GOOD) == []


@pytest.mark.parametrize(("code", "mutate"), MUTATIONS)
def test_linter_flags_each_class_of_problem(checker: ModuleType, code: str, mutate) -> None:
    mutated = mutate(GOOD)
    assert mutated != GOOD, "mutation did not change the template"
    codes = {v.code for v in checker.check_workflow("bad.yml", mutated)}
    assert code in codes


def test_safe_expressions_in_run_are_not_flagged(checker: ModuleType) -> None:
    text = GOOD.replace(
        "echo hello", "echo ${{ github.event_name }} ${{ github.sha }} ${{ github.run_id }}"
    )
    assert checker.check_workflow("ok.yml", text) == []


def test_gitleaks_style_secrets_module_is_not_a_secret_reference(checker: ModuleType) -> None:
    text = GOOD.replace("echo hello", "python3 -c 'import secrets; print(secrets.token_hex(8))'")
    assert checker.check_workflow("ok.yml", text) == []


def test_github_token_secret_is_allowed(checker: ModuleType) -> None:
    text = GOOD.replace(
        "echo hello", "gh api user\n        env:\n          GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}"
    )
    assert not [v for v in checker.check_workflow("ok.yml", text) if v.code == "SEC001"]


def test_local_actions_are_exempt_from_pinning(checker: ModuleType) -> None:
    text = GOOD.replace("echo hello", "echo hi\n      - uses: ./")
    assert not [v for v in checker.check_workflow("ok.yml", text) if v.code.startswith("PIN")]


def test_composite_action_injection_is_flagged(checker: ModuleType) -> None:
    action = """\
name: a
runs:
  using: composite
  steps:
    - shell: bash
      run: echo ${{ inputs.path }}
"""
    assert {v.code for v in checker.check_action("action.yml", action)} == {"INJ001"}


def test_invalid_yaml_is_reported_not_raised(checker: ModuleType) -> None:
    violations = checker.check_workflow("broken.yml", "a: [unclosed")
    assert [v.code for v in violations] == ["PARSE"]


def test_violation_lines_point_at_the_offending_line(checker: ModuleType) -> None:
    bad = GOOD.replace(f"actions/checkout@{SHA} # v7.0.1", "actions/checkout@v4")
    violation = next(v for v in checker.check_workflow("bad.yml", bad) if v.code == "PIN001")
    assert bad.splitlines()[violation.line - 1].strip().startswith("- uses: actions/checkout@v4")


def test_main_exit_codes(checker: ModuleType, tmp_path: Path) -> None:
    clean = tmp_path / "clean.yml"
    clean.write_text(GOOD, encoding="utf-8")
    dirty = tmp_path / "dirty.yml"
    dirty.write_text(GOOD.replace("ubuntu-24.04", "ubuntu-latest"), encoding="utf-8")
    assert checker.main([str(clean)]) == 0
    assert checker.main([str(dirty)]) == 1
    assert checker.main([str(tmp_path / "missing.yml")]) == 2


def test_yaml_loader_is_safe_loader(checker: ModuleType) -> None:
    """A workflow from a pull request must never be able to construct arbitrary Python objects."""
    with pytest.raises(yaml.YAMLError):
        checker.load_yaml("x: !!python/object/apply:os.system ['true']")


# --- gate_summary: output hygiene for untrusted reports ------------------------------------------


def _report(**overrides: object) -> dict:
    report: dict = {
        "schema": "pgctl.report/v1",
        "service": {"name": "shop-api"},
        "summary": {
            "overall_score": 87.5,
            "grade": "B",
            "coverage": 0.92,
            "counts": {"pass": 40, "fail": 3, "open_question": 2},
        },
        "pillars": {
            "security": {"score": 80, "coverage": 90, "pass": 10, "fail": 2, "open_question": 1},
            "reliability": {"score": 95, "coverage": 1, "pass": 12, "fail": 0, "open_question": 0},
        },
        "findings": [
            {
                "rule_id": "K8S-SEC-002",
                "severity": "medium",
                "status": "fail",
                "title": "m",
                "resource": "r",
            },
            {
                "rule_id": "K8S-SEC-001",
                "severity": "critical",
                "status": "fail",
                "title": "c",
                "resource": "r",
            },
            {
                "rule_id": "K8S-REL-001",
                "severity": "high",
                "status": "pass",
                "title": "p",
                "resource": "r",
            },
        ],
    }
    report.update(overrides)
    return report


def test_markdown_contains_score_table_and_orders_failures_by_severity(summary: ModuleType) -> None:
    gate = {"exit_code": "0", "fail_under": "80", "fail_on": "high", "min_coverage": ""}
    markdown = summary.render_markdown(_report(), gate)
    assert "## Resilience Gate: PASS" in markdown
    assert "| Overall score | 87.5 |" in markdown
    assert "| Coverage | 92% |" in markdown
    assert "fail-under 80, fail-on high" in markdown
    assert "| security | 80 | 90% |" in markdown
    assert "| reliability | 95 | 100% |" in markdown
    assert markdown.index("K8S-SEC-001") < markdown.index("K8S-SEC-002")
    assert "K8S-REL-001" not in markdown, "passing findings are not listed as failures"


def test_exit_code_maps_to_verdict(summary: ModuleType) -> None:
    for code, word in (("1", "FAIL (gate)"), ("2", "ERROR (exit 2)")):
        text = summary.render_markdown(_report(), {"exit_code": code})
        assert f"Resilience Gate: {word}" in text


def test_untrusted_strings_cannot_break_out_of_the_table(summary: ModuleType) -> None:
    evil = "x | y\n## injected <img src=x onerror=alert(1)> `tick`\r::set-output name=a::b"
    report = _report(
        findings=[
            {"rule_id": evil, "severity": "high", "status": "fail", "title": evil, "resource": evil}
        ]
    )
    markdown = summary.render_markdown(report, {"exit_code": "1"})
    assert "<img" not in markdown
    assert "\n## injected" not in markdown
    row = next(line for line in markdown.splitlines() if "injected" in line)
    assert row.count("\\|") >= 3
    assert "\r" not in markdown


def test_long_values_are_truncated_and_findings_capped(summary: ModuleType) -> None:
    findings = [
        {
            "rule_id": f"R-{i:03}",
            "severity": "low",
            "status": "fail",
            "title": "t" * 500,
            "resource": "r",
        }
        for i in range(25)
    ]
    markdown = summary.render_markdown(_report(findings=findings), {"exit_code": "1"})
    assert "...and 15 more" in markdown
    assert "t" * 150 not in markdown


def test_missing_report_yields_error_summary(summary: ModuleType) -> None:
    markdown = summary.render_markdown(None, {"exit_code": "2"}, "report not found: x")
    assert "No usable report was produced: report not found: x" in markdown


@pytest.mark.parametrize(
    ("summary_block", "expected"),
    [
        (
            {"overall_score": 87.5, "grade": "B", "coverage": 0.9},
            {"score": "87.5", "grade": "B", "coverage": "90%"},
        ),
        (
            {"overall_score": None, "grade": "N/A", "coverage": 40},
            {"score": "", "grade": "N/A", "coverage": "40%"},
        ),
        (
            {"overall_score": 50, "grade": "B\nevil=1", "coverage": 1},
            {"score": "50", "grade": "", "coverage": "100%"},
        ),
        ({}, {"score": "", "grade": "", "coverage": ""}),
    ],
)
def test_outputs_are_whitelisted(summary: ModuleType, summary_block: dict, expected: dict) -> None:
    assert summary.extract_outputs({"summary": summary_block}) == expected


def test_outputs_for_missing_report_are_empty(summary: ModuleType) -> None:
    assert summary.extract_outputs(None) == {"score": "", "grade": "", "coverage": ""}


def test_load_report_rejects_bad_documents(
    summary: ModuleType, tmp_path: Path, monkeypatch
) -> None:
    with pytest.raises(summary.ReportError, match="not found"):
        summary.load_report(tmp_path / "nope.json")
    junk = tmp_path / "junk.json"
    junk.write_text("{not json", encoding="utf-8")
    with pytest.raises(summary.ReportError, match="not readable JSON"):
        summary.load_report(junk)
    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({"schema": "something/else"}), encoding="utf-8")
    with pytest.raises(summary.ReportError, match="pgctl.report/v1"):
        summary.load_report(wrong)
    monkeypatch.setattr(summary, "MAX_REPORT_BYTES", 10)
    big = tmp_path / "big.json"
    big.write_text(json.dumps(_report()), encoding="utf-8")
    with pytest.raises(summary.ReportError, match="over the"):
        summary.load_report(big)


def test_main_writes_summary_outputs_and_markdown(summary: ModuleType, tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    report.write_text(json.dumps(_report()), encoding="utf-8")
    step_summary, outputs, markdown = tmp_path / "s.md", tmp_path / "o.txt", tmp_path / "c.md"
    code = summary.main(
        [
            "--report", str(report), "--exit-code", "1", "--fail-under", "90",
            "--summary", str(step_summary), "--output", str(outputs), "--markdown", str(markdown),
        ]
    )  # fmt: skip
    assert code == 0, "the verdict is applied by the caller, not by this script"
    assert "Resilience Gate: FAIL (gate)" in step_summary.read_text(encoding="utf-8")
    assert outputs.read_text(encoding="utf-8").splitlines() == [
        "score=87.5",
        "grade=B",
        "coverage=92%",
    ]
    assert markdown.read_text(encoding="utf-8") == step_summary.read_text(encoding="utf-8")


def test_main_without_report_still_succeeds_and_explains(
    summary: ModuleType, tmp_path: Path
) -> None:
    out = tmp_path / "o.txt"
    summary_file = tmp_path / "s.md"
    code = summary.main(
        ["--report", str(tmp_path / "none.json"), "--exit-code", "2",
         "--summary", str(summary_file), "--output", str(out)]
    )  # fmt: skip
    assert code == 0
    assert "No usable report" in summary_file.read_text(encoding="utf-8")
    assert out.read_text(encoding="utf-8").splitlines() == ["score=", "grade=", "coverage="]
