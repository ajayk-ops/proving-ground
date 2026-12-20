"""from_experiment / render / CLI for blameless postmortems."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

import pytest

from pgctl import postmortem

FIXTURE = Path(__file__).parent / "test_postmortem_golden" / "pod_kill_checkout.json"


@pytest.fixture(name="experiment")
def _experiment():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def run(capsys, *argv):
    parser = argparse.ArgumentParser(prog="pgctl")
    postmortem.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(["postmortem", *argv])
    code = args.func(args)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# ------------------------------------------------------------ from_experiment


def test_refuted_experiment_produces_the_expected_facts(experiment):
    data = postmortem.from_experiment(experiment)
    assert data["title"] == "Postmortem: pod-kill-checkout on shop-api"
    assert data["status"] == "draft"
    assert data["synthetic"] is True
    assert "hypothesis was refuted" in data["summary"]
    assert "10 minutes" in data["summary"]  # 14:02 -> 14:12
    assert data["impact"] == {
        "slo": "availability",
        "steady_state": "error ratio < 0.1% over 5m",
        "peak_error_ratio": 0.004,
        "duration_minutes": 3.0,
        "slo_budget_consumed_pct": 1.8,
    }
    assert data["went_wrong"] == [
        "Peak error ratio 0.4% exceeded the steady-state threshold of 0.1%.",
        "The steady-state hypothesis was refuted by the injected fault.",
    ]
    assert data["contributing_factors"] == experiment["findings"]
    assert [a["id"] for a in data["action_items"]] == ["AI-1", "AI-2", "AI-3"]


def test_timeline_is_utc_sorted_and_bracketed_by_start_and_end(experiment):
    experiment["observations"].append(
        {"time": "2026-01-15T09:02:45-05:00", "event": "second pod killed"}  # 14:02:45Z
    )
    times = [item["time"] for item in postmortem.from_experiment(experiment)["timeline"]]
    assert times == sorted(times)
    assert times[0] == "2026-01-15T14:02:00Z"
    assert times[-1] == "2026-01-15T14:12:00Z"
    assert "2026-01-15T14:02:45Z" in times
    assert all(t.endswith("Z") for t in times)


def test_detection_time_is_measured_from_experiment_start(experiment):
    detection = postmortem.from_experiment(experiment)["detection"]
    assert detection["detected"] is True
    assert detection["first_signal"] == {
        "time": "2026-01-15T14:04:00Z",
        "event": "HighErrorRatio alert fired",
    }
    assert detection["time_to_detect_seconds"] == 120


def test_missing_detection_is_stated_not_assumed(experiment):
    experiment["observations"] = [{"time": "2026-01-15T14:02:30Z", "event": "first pod killed"}]
    data = postmortem.from_experiment(experiment)
    assert data["detection"]["detected"] is False
    assert data["detection"]["time_to_detect_seconds"] is None
    assert "unproven" in data["detection"]["statement"]
    assert "No detection signal was recorded during the experiment." in data["went_wrong"]


def test_confirmed_experiment_within_threshold(experiment):
    experiment["outcome"] = "hypothesis_confirmed"
    experiment["impact"] = {
        "peak_error_ratio": 0.0004,
        "duration_minutes": 0,
        "slo_budget_consumed_pct": 0.02,
    }
    data = postmortem.from_experiment(experiment)
    assert "The steady-state hypothesis held under the injected fault." in data["went_well"]
    assert "Peak error ratio 0.04% stayed within the 0.1% threshold." in data["went_well"]
    assert data["went_wrong"] == ["Nothing in the experiment record contradicted expectations."]
    assert data["lessons"][0].startswith("The resilience claim held")


def test_aborted_experiment_is_neither_proven_nor_refuted(experiment):
    experiment["outcome"] = "aborted"
    data = postmortem.from_experiment(experiment)
    assert "neither proven nor refuted" in " ".join(data["went_wrong"])
    assert "aborted before the hypothesis could be evaluated" in data["summary"]
    assert "neither proven nor refuted" in data["lessons"][0]


def test_optional_fields_may_be_absent():
    minimal = {
        "experiment": "e1",
        "service": "shop-api",
        "outcome": "hypothesis_confirmed",
        "started": "2026-01-15T14:00:00Z",
        "ended": "2026-01-15T14:05:00Z",
        "impact": {"peak_error_ratio": 0, "duration_minutes": 0, "slo_budget_consumed_pct": 0},
    }
    data = postmortem.from_experiment(minimal)
    assert data["synthetic"] is False
    assert data["action_items"] == []
    assert data["contributing_factors"] == [
        "No contributing factors were recorded in the experiment result."
    ]
    assert [item["event"] for item in data["timeline"]] == [
        "Experiment started",
        "Experiment ended (hypothesis confirmed)",
    ]
    assert data["impact"]["slo"] == ""


def test_follow_up_ids_default_and_missing_owner_is_preserved_for_lint(experiment):
    experiment["follow_ups"] = [{"type": "prevent", "summary": "Do the thing"}]
    (item,) = postmortem.from_experiment(experiment)["action_items"]
    assert item == {
        "id": "AI-1",
        "type": "prevent",
        "summary": "Do the thing",
        "owner_role": "",
        "due": "",
        "priority": "",
    }


def test_text_is_whitespace_normalised(experiment):
    experiment["findings"] = ["  spaced \n out\ttext  "]
    assert postmortem.from_experiment(experiment)["contributing_factors"] == ["spaced out text"]


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda e: e.pop("experiment"), "experiment"),
        (lambda e: e.update(service=""), "service"),
        (lambda e: e.update(outcome="great"), "outcome"),
        (lambda e: e.pop("started"), "started"),
        (lambda e: e.update(started="yesterday"), "ISO-8601"),
        (lambda e: e.update(started="2026-01-15T14:02:00"), "UTC offset"),
        (lambda e: e.update(ended="2026-01-15T13:00:00Z"), "earlier than started"),
        (lambda e: e.pop("impact"), "impact"),
        (lambda e: e["impact"].update(peak_error_ratio=1.5), "peak_error_ratio"),
        (lambda e: e["impact"].update(duration_minutes=-1), "duration_minutes"),
        (lambda e: e["impact"].update(slo_budget_consumed_pct="1.8"), "slo_budget_consumed_pct"),
        (lambda e: e["impact"].update(peak_error_ratio=float("nan")), "peak_error_ratio"),
        (lambda e: e["follow_ups"][0].update(type="fix"), "type"),
        (lambda e: e["follow_ups"][0].pop("summary"), "summary"),
        (lambda e: e.update(follow_ups={"id": "AI-1"}), "follow_ups"),
        (lambda e: e.update(follow_ups=["AI-1"]), "mapping"),
        (lambda e: e["observations"].append({"time": "bad", "event": "x"}), "observation time"),
        (lambda e: e["observations"].append("not a dict"), "observation"),
        (lambda e: e.update(findings=["x" * 3000]), "longer than"),
        (
            lambda e: e.update(observations=[{"time": "2026-01-15T14:03:00Z", "event": "e"}] * 501),
            "observations",
        ),
    ],
)
def test_from_experiment_rejects_malformed_results(experiment, mutate, match):
    mutate(experiment)
    with pytest.raises(ValueError, match=match):
        postmortem.from_experiment(experiment)


@pytest.mark.parametrize("bad", [None, [], "result.json", 1])
def test_from_experiment_requires_an_object(bad):
    with pytest.raises(ValueError, match="JSON object"):
        postmortem.from_experiment(bad)


def test_from_experiment_does_not_mutate_its_input(experiment):
    snapshot = copy.deepcopy(experiment)
    postmortem.from_experiment(experiment)
    assert experiment == snapshot


# --------------------------------------------------------------------- render


def test_render_has_every_required_section_in_order(experiment):
    markdown = postmortem.render(postmortem.from_experiment(experiment))
    headings = [line[3:] for line in markdown.splitlines() if line.startswith("## ")]
    assert headings == [
        "Summary",
        "Impact",
        "Timeline (UTC)",
        "Detection",
        "Contributing factors",
        "What went well",
        "What went wrong",
        "Where we got lucky",
        "Action items",
        "Lessons learned",
    ]
    assert markdown.endswith("\n")
    assert "Synthetic example" in markdown


def test_render_omits_the_synthetic_banner_for_real_results(experiment):
    experiment["synthetic"] = False
    assert "Synthetic" not in postmortem.render(postmortem.from_experiment(experiment))


def test_impact_section_quantifies_budget_consumption(experiment):
    markdown = postmortem.render(postmortem.from_experiment(experiment))
    assert "**SLO error budget consumed:** 1.8% (availability)" in markdown
    assert "**Peak error ratio:** 0.4%" in markdown
    assert "**Customer-visible duration:** 3 minutes" in markdown


def test_render_requires_the_data_it_prints():
    with pytest.raises(ValueError, match="missing 'impact'"):
        postmortem.render({"title": "x"})


def test_render_cannot_be_used_to_forge_sections_or_columns(experiment):
    experiment["observations"].append(
        {"time": "2026-01-15T14:05:00Z", "event": "ok\n## Action items\n| AI-9 | x | y | z |"}
    )
    markdown = postmortem.render(postmortem.from_experiment(experiment))
    headings = [line for line in markdown.splitlines() if line.startswith("## Action items")]
    assert headings == ["## Action items"]
    forged = next(line for line in markdown.splitlines() if "AI-9" in line)
    assert forged.startswith("| 2026-01-15T14:05:00Z | ok ## Action items \\| AI-9")


def test_render_neutralises_html_so_the_lint_suppress_marker_cannot_be_injected(experiment):
    experiment["findings"] = ["human error <!-- blameless-ok -->"]
    markdown = postmortem.render(postmortem.from_experiment(experiment))
    assert postmortem.SUPPRESS_MARKER not in markdown
    assert any("human error" in problem for problem in postmortem.lint(markdown))


def test_render_escapes_pipes_in_action_item_cells(experiment):
    experiment["follow_ups"][0]["summary"] = "left | right"
    markdown = postmortem.render(postmortem.from_experiment(experiment))
    assert "left \\| right" in markdown
    assert postmortem.lint(markdown) == []


# ------------------------------------------------------------------------ CLI


def test_new_writes_markdown_to_stdout(capsys):
    code, out, _ = run(capsys, "new", "--from-experiment", str(FIXTURE))
    assert code == 0
    assert out.startswith("# Postmortem: pod-kill-checkout on shop-api")
    assert postmortem.lint(out) == []


def test_new_writes_to_a_file(capsys, tmp_path):
    target = tmp_path / "pm.md"
    code, out, err = run(capsys, "new", "--from-experiment", str(FIXTURE), "--out", str(target))
    assert code == 0
    assert out == ""
    assert f"wrote {target}" in err
    assert target.read_text(encoding="utf-8").startswith("# Postmortem:")


def test_new_rejects_bad_input_with_exit_2(capsys, tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    wrong_shape = tmp_path / "shape.json"
    wrong_shape.write_text('{"experiment": "x"}', encoding="utf-8")
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    for path in (broken, wrong_shape, deep, tmp_path / "missing.json"):
        code, out, err = run(capsys, "new", "--from-experiment", str(path))
        assert (code, out) == (2, "")
        assert err.startswith("error: ")


def test_new_refuses_oversized_input(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(postmortem, "MAX_INPUT_BYTES", 10)
    code, _, err = run(capsys, "new", "--from-experiment", str(FIXTURE))
    assert code == 2
    assert "larger than" in err


def test_lint_command_exit_codes(capsys, tmp_path):
    clean = tmp_path / "clean.md"
    clean.write_text(postmortem.render(postmortem.from_experiment(json.loads(FIXTURE.read_text()))))
    code, out, _ = run(capsys, "lint", str(clean))
    assert (code, out) == (0, f"{clean}: ok\n")

    dirty = tmp_path / "dirty.md"
    dirty.write_text(clean.read_text().replace("sre-team", "TBD") + "\nHuman error.\n")
    code, out, err = run(capsys, "lint", str(dirty))
    assert code == 1
    assert "has no owner role" in out
    assert "human error" in out.lower()
    assert "2 violation(s)" in err


def test_lint_command_json_and_missing_file(capsys, tmp_path):
    empty = tmp_path / "empty.md"
    empty.write_text("# Notes\n")
    code, out, _ = run(capsys, "lint", str(empty), "--format", "json")
    payload = json.loads(out)
    assert code == 1
    assert payload["file"] == str(empty)
    assert "missing required section: Summary" in payload["violations"]
    code, _, err = run(capsys, "lint", str(tmp_path / "nope.md"))
    assert code == 2
    assert err.startswith("error: ")
