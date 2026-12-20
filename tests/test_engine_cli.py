"""CLI behaviour: exit codes, gates, outputs, sibling command groups."""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pgctl import cli
from pgctl.api import assess
from pgctl.report import OUTPUT_FILES, rules_markdown
from pgctl.rules import load_rules

ROOT = Path(__file__).parent.parent
GOLD = ROOT / "tests" / "fixtures" / "engine" / "gold"


def run(*argv: str) -> int:
    return cli.main(list(argv))


@pytest.fixture
def broken(tmp_path: Path) -> Path:
    root = tmp_path / "broken"
    shutil.copytree(GOLD, root)
    path = root / "k8s" / "app.yaml"
    path.write_text(path.read_text().replace("privileged: false", "privileged: true"))
    return root


def test_assess_clean_tree_exits_zero_and_prints_a_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run("assess", str(GOLD)) == 0
    out = capsys.readouterr().out
    assert "score    100/100   grade A   coverage 100%" in out
    assert "Security" in out


def test_json_format_is_pure_json_on_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("assess", str(GOLD), "--format", "json", "--fail-under", "101") == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == assess(str(GOLD))
    assert "gate failed" in captured.err  # gate chatter goes to stderr, never into the JSON


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], 0),
        (["--fail-under", "98"], 0),
        (["--fail-under", "99"], 1),
        (["--min-coverage", "100"], 0),
        (["--fail-on", "critical"], 1),  # privileged: true is a critical finding
        (["--fail-on", "high"], 1),
        (["--fail-on", "medium"], 1),
    ],
)
def test_gates_on_a_tree_with_one_critical_failure(
    broken: Path, flags: list[str], expected: int
) -> None:
    assert run("assess", str(broken), *flags) == expected


def test_fail_on_only_counts_failures_at_or_above_the_threshold(tmp_path: Path) -> None:
    root = tmp_path / "t"
    shutil.copytree(GOLD, root)
    path = root / "k8s" / "app.yaml"
    path.write_text(
        path.read_text().replace("          imagePullPolicy: IfNotPresent\n", "")
    )  # low
    assert run("assess", str(root), "--fail-on", "medium") == 0
    assert run("assess", str(root), "--fail-under", "100") == 1


def test_min_coverage_gate_fails_when_evidence_is_missing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run("assess", str(GOLD / "k8s"), "--min-coverage", "60") == 1
    assert "below --min-coverage" in capsys.readouterr().err
    assert run("assess", str(GOLD / "k8s")) == 0  # without the gate, open questions do not fail


def test_fail_under_with_no_score_fails_closed(tmp_path: Path) -> None:
    (tmp_path / "empty.yaml").write_text("a: 1\n")
    assert run("assess", str(tmp_path), "--fail-under", "1") == 1


@pytest.mark.parametrize(
    "argv",
    [
        ["assess", "/definitely/not/here"],
        ["assess"],
        ["assess", str(GOLD), "--fail-on", "low"],
        ["assess", str(GOLD), "--format", "xml"],
        ["frobnicate"],
        [],
        ["rules"],
        ["rules", "explain", "NOPE-999"],
        ["report", "/definitely/not/here.json", "--html", "x.html"],
    ],
)
def test_usage_and_input_errors_exit_two(argv: list[str]) -> None:
    assert cli.main(argv) == 2


def test_malformed_single_file_and_invalid_service_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [1, 2\n")
    assert run("assess", str(bad)) == 2
    assert "invalid YAML at line" in capsys.readouterr().err  # a message, not a traceback
    service = tmp_path / "service.yaml"
    service.write_text((GOLD / "service.yaml").read_text().replace("tier: 1", "tier: 9"))
    assert run("assess", str(GOLD), "--service", str(service)) == 2
    assert "metadata.tier" in capsys.readouterr().err


def test_help_and_version_exit_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("--help") == 0
    assert run("version") == 0
    assert "pgctl 0." in capsys.readouterr().out


def test_out_directory_gets_all_six_files(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert run("assess", str(GOLD), "--out", str(out)) == 0
    assert sorted(p.name for p in out.iterdir()) == sorted(OUTPUT_FILES)
    assert json.loads((out / "report.json").read_text())["schema"] == "pgctl.report/v1"


def test_report_command_renders_html_and_validates_input(tmp_path: Path) -> None:
    report_path = tmp_path / "report.json"
    assert run("assess", str(GOLD), "--out", str(tmp_path / "o")) == 0
    shutil.copy(tmp_path / "o" / "report.json", report_path)
    html_path = tmp_path / "card.html"
    assert run("report", str(report_path), "--html", str(html_path)) == 0
    assert html_path.read_text().startswith("<!doctype html>")
    assert run("report", str(report_path)) == 2  # nothing to render
    other = tmp_path / "other.json"
    other.write_text('{"schema": "something/else"}')
    assert run("report", str(other), "--html", str(html_path)) == 2
    other.write_text("{not json")
    assert run("report", str(other), "--html", str(html_path)) == 2
    assert run("report", str(report_path), "--out", str(tmp_path / "all")) == 0


def test_deterministic_output_is_byte_identical(tmp_path: Path) -> None:
    for name in ("a", "b"):
        assert run("assess", str(GOLD), "--out", str(tmp_path / name)) == 0
    for name in OUTPUT_FILES:
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()
    assert run("assess", str(GOLD), "--no-deterministic", "--out", str(tmp_path / "c")) == 0
    assert json.loads((tmp_path / "c" / "report.json").read_text())["generated_at"]


def test_diff_command(tmp_path: Path, broken: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for name, target in (("good", GOLD), ("bad", broken)):
        run("assess", str(target), "--out", str(tmp_path / name))
    capsys.readouterr()
    good, bad = (str(tmp_path / n / "report.json") for n in ("good", "bad"))
    assert run("diff", good, bad) == 0
    assert "regressed (1): K8S-SEC-004" in capsys.readouterr().out
    assert run("diff", good, bad, "--fail-on-regression") == 1
    assert run("diff", bad, good, "--fail-on-regression") == 0
    capsys.readouterr()
    assert run("diff", good, bad, "--format", "json") == 0
    assert json.loads(capsys.readouterr().out)["regressed"] == ["K8S-SEC-004"]


def test_rules_list_and_explain(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("rules", "list") == 0
    text = capsys.readouterr().out
    assert "K8S-SEC-001" in text
    assert f"{len(load_rules())} rules" in text
    assert run("rules", "list", "--format", "json", "--pillar", "cost", "--severity", "low") == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed
    assert {r["pillar"] for r in listed} == {"cost"}
    assert run("rules", "explain", "k8s-sec-004") == 0
    assert "Why it matters" in capsys.readouterr().out
    assert run("rules", "explain", "TF-SEC-001", "--format", "json") == 0
    assert json.loads(capsys.readouterr().out)["id"] == "TF-SEC-001"


def test_committed_rule_catalogue_is_up_to_date() -> None:
    committed = (ROOT / "docs" / "rules.md").read_text()
    assert committed == rules_markdown(load_rules()), "regenerate: pgctl rules list --format md"


def test_sibling_command_groups_are_registered() -> None:
    for group in ("slo", "redundancy", "postmortem"):
        assert cli.main([group, "--help"]) == 0


def test_missing_sibling_module_is_skipped_but_other_import_errors_are_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = importlib.import_module

    def without_slo(name: str, *args: object) -> object:
        if name == "pgctl.slo":
            raise ImportError("gone", name="pgctl.slo")
        return real(name, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(importlib, "import_module", without_slo)
    assert cli.main(["version"]) == 0
    assert cli.main(["slo", "--help"]) == 2

    def broken_dependency(name: str, *args: object) -> object:
        if name == "pgctl.slo":
            raise ImportError("no module named yaml", name="yaml")
        return real(name, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(importlib, "import_module", broken_dependency)
    with pytest.raises(ImportError):
        cli.build_parser()


def test_module_entrypoint_runs() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pgctl", "version"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert result.stdout.startswith("pgctl ")


def test_sarif_output_uses_repo_relative_uris(
    tmp_path: Path, broken: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(broken.parent)
    out = tmp_path / "r.sarif"
    assert run("assess", "broken", "--sarif", str(out)) == 0
    sarif = json.loads(out.read_text())
    uri = sarif["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]
    assert uri["uri"] == "broken/k8s/app.yaml"
    # A single file as the target resolves relative to its directory.
    assert run("assess", str(broken / "k8s" / "app.yaml"), "--sarif", str(out)) == 0


def test_unwritable_output_path_is_a_clean_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "blocker").write_text("a file, so nothing can be created beneath it")
    assert run("assess", str(GOLD), "--sarif", str(tmp_path / "blocker" / "dir.sarif")) == 2
    assert capsys.readouterr().err.startswith("pgctl: error:")


def test_sarif_output_creates_missing_parent_directories(tmp_path: Path) -> None:
    """The composite action writes to out/gate/pgctl.sarif before that directory exists."""
    target = tmp_path / "out" / "gate" / "pgctl.sarif"
    assert run("assess", str(GOLD), "--sarif", str(target)) == 0
    assert json.loads(target.read_text())["version"] == "2.1.0"
