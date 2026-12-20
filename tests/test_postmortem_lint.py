"""Postmortem linter: blame language, structure, impact quantification and action items."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pgctl import postmortem

GOLDEN_DIR = Path(__file__).parent / "test_postmortem_golden"
GOOD = (GOLDEN_DIR / "pod_kill_checkout.md").read_text(encoding="utf-8")


def with_extra(sentence: str) -> str:
    """The good postmortem with one extra line appended inside 'Contributing factors'."""
    return GOOD.replace("## What went well", f"- {sentence}\n\n## What went well", 1)


def test_the_reference_postmortem_is_clean():
    assert postmortem.lint(GOOD) == []


def test_lint_is_idempotent_and_returns_a_fresh_list():
    first = postmortem.lint("# empty")
    assert first == postmortem.lint("# empty")
    first.append("x")
    assert "x" not in postmortem.lint("# empty")


# ------------------------------------------------------------- blame language


@pytest.mark.parametrize(
    ("sentence", "fragment"),
    [
        ("This was human error.", "human error"),
        ("Root cause: operator error during the rollout.", "operator error"),
        ("The on-call engineer was careless.", "careless"),
        ("Their negligence delayed the page.", "negligence"),
        ("The reviewer was incompetent.", "incompetent"),
        ("Somebody should have known better.", "should have known"),
        ("Nobody shouldn't have known.", "have known"),
        ("It was Dana's fault.", "Dana's fault"),
        ("The mistake of the deployer.", "mistake of"),
        ("That was their fault.", "their fault"),
        ("The on-call forgot to silence the alert.", "forgot to"),
        ("Someone neglected to update the runbook.", "neglected to"),
        ("The config was fat-fingered.", "fat-fingered"),
        ("A sloppy change reached production.", "sloppy"),
        ("Reckless deploys caused it.", "Reckless"),
        ("The release manager is to blame.", "to blame"),
        ("The contractor was blamed for the outage.", "blamed"),
        ("HUMAN ERROR", "HUMAN ERROR"),
    ],
)
def test_blame_phrases_are_flagged_with_line_numbers(sentence, fragment):
    problems = postmortem.lint(with_extra(sentence))
    assert len(problems) >= 1
    assert any(fragment.lower() in problem.lower() for problem in problems)
    line = next(
        i for i, text in enumerate(with_extra(sentence).splitlines(), 1) if sentence in text
    )
    assert all(problem.startswith(f"line {line}:") for problem in problems)


@pytest.mark.parametrize(
    "sentence",
    [
        "Marcus Webb forgot the flag.",
        "The change was introduced by Jane Doe during a refactor.",
        "Triggered by Priya Nair on the release branch.",
        "Dana messed up the failover.",
        "Ping @jdoe about the alert.",
        "Contact jane.doe@example.com for details.",
    ],
)
def test_individuals_are_flagged(sentence):
    problems = postmortem.lint(with_extra(sentence))
    assert len(problems) == 1
    assert "individual" in problems[0]


@pytest.mark.parametrize(
    "sentence",
    [
        "This review is blameless and examines systems, not people.",
        "No individual is blamed for this outage.",
        "We do not blame anyone; we fix the process.",
        "Fault tolerance was exercised and fault injection ran for 5m.",
        "The fault domain spanned one zone.",
        "Pods failed to start because the readiness probe was misconfigured.",
        "The change was deployed by the platform-team pipeline.",
        "The rollout was approved by Change Advisory Board.",
        "Triggered by Chaos Mesh, as designed.",
        "Release v1.2.3@sha256 was pinned.",
        "An alert should have fired within two minutes, but the rule only looks at 10m windows.",
    ],
)
def test_neutral_and_system_oriented_language_is_not_flagged(sentence):
    assert postmortem.lint(with_extra(sentence)) == []


def test_code_blocks_are_not_scanned():
    quoted = with_extra("Log excerpt:\n\n```\nuser error: invalid token\nHuman error\n```")
    assert postmortem.lint(quoted) == []
    tilde = with_extra("Log:\n\n~~~\nhuman error\n~~~")
    assert postmortem.lint(tilde) == []


def test_inline_suppression_marker_skips_exactly_one_line():
    quoted = with_extra('Customer quote: "human error" <!-- blameless-ok -->')
    assert postmortem.lint(quoted) == []
    twice = with_extra('Customer quote: "human error" <!-- blameless-ok -->\n- Also human error.')
    assert len(postmortem.lint(twice)) == 1


def test_each_distinct_problem_on_a_line_is_reported():
    problems = postmortem.lint(with_extra("Careless human error by @jdoe."))
    assert len(problems) == 3


# ------------------------------------------------------------------ structure


@pytest.mark.parametrize("section", postmortem.REQUIRED_SECTIONS)
def test_every_required_section_is_enforced(section):
    marker = f"## {section}"
    stripped = "\n".join(
        line.replace(marker, "## Renamed") if line.startswith(marker) else line
        for line in GOOD.splitlines()
    )
    assert f"missing required section: {section}" in postmortem.lint(stripped)


def test_heading_matching_is_case_insensitive_and_ignores_level_and_suffix():
    relaxed = (
        GOOD.replace("## Timeline (UTC)", "### TIMELINE")
        .replace("## Action items", "# Action Items")
        .replace("## Summary", "## Summary of the experiment")
    )
    assert postmortem.lint(relaxed) == []


def test_an_empty_document_reports_every_missing_section():
    problems = postmortem.lint("")
    assert [p for p in problems if p.startswith("missing required section")] == [
        f"missing required section: {name}" for name in postmortem.REQUIRED_SECTIONS
    ]


# --------------------------------------------------------------------- impact


def test_unquantified_impact_is_flagged():
    vague = GOOD.replace(
        "- **SLO error budget consumed:** 1.8% (availability)\n"
        "- **Peak error ratio:** 0.4%\n"
        "- **Customer-visible duration:** 3 minutes\n"
        "- **Steady-state definition:** error ratio &lt; 0.1% over 5m",
        "Some customers noticed errors for a while.",
    )
    problems = postmortem.lint(vague)
    assert any("Impact is not quantified" in p for p in problems)
    assert any("error budget consumed" in p for p in problems)


def test_impact_with_numbers_but_no_budget_is_flagged_separately():
    no_budget = GOOD.replace("- **SLO error budget consumed:** 1.8% (availability)\n", "")
    problems = postmortem.lint(no_budget)
    assert not any("not quantified" in p for p in problems)
    assert any("does not state SLO error budget consumed" in p for p in problems)


def test_budget_percentage_in_prose_is_accepted():
    prose = GOOD.replace(
        "- **SLO error budget consumed:** 1.8% (availability)",
        "The incident spent 2.5% of the monthly error budget.",
    )
    assert postmortem.lint(prose) == []


# ---------------------------------------------------------------- action items


def replace_row(old: str, new: str) -> str:
    assert old in GOOD
    return GOOD.replace(old, new, 1)


@pytest.mark.parametrize("owner", ["", "—", "TBD", "tbd", "none", "unassigned", "N/A", "?"])
def test_missing_owner_role_is_flagged(owner):
    row = replace_row("| AI-1 | prevent | platform-team |", f"| AI-1 | prevent | {owner} |")
    problems = postmortem.lint(row)
    assert len(problems) == 1
    assert "action item AI-1 has no owner role" in problems[0]


@pytest.mark.parametrize("due", ["", "—", "TBD", "soon", "2026/02/01", "01-02-2026", "2026-13-45"])
def test_missing_or_malformed_due_date_is_flagged(due):
    row = replace_row("| platform-team | 2026-02-01 |", f"| platform-team | {due} |")
    problems = postmortem.lint(row)
    assert len(problems) == 1
    assert "action item AI-1" in problems[0]
    assert "due" in problems[0]


def test_unknown_action_type_is_flagged():
    (problem,) = postmortem.lint(replace_row("| AI-2 | detect |", "| AI-2 | fix |"))
    assert problem.startswith("line ")
    assert "action item AI-2 has type 'fix'" in problem
    assert "expected one of prevent, detect, mitigate, process" in problem


def test_all_four_action_types_are_accepted():
    assert set(postmortem.ACTION_TYPES) == {"prevent", "detect", "mitigate", "process"}
    for kind in postmortem.ACTION_TYPES:
        assert postmortem.lint(replace_row("| AI-2 | detect |", f"| AI-2 | {kind} |")) == []


def test_empty_action_item_table_is_flagged():
    header_only = "\n".join(
        line for line in GOOD.splitlines() if not line.startswith(("| AI-", "| ID"))
    )
    problems = postmortem.lint(header_only)
    assert any("lists no items" in p for p in problems)


def test_action_table_without_owner_or_due_columns_is_flagged():
    stripped = GOOD.replace("| Owner (role) | Due |", "| Team | When |")
    problems = postmortem.lint(stripped)
    assert any("has no Owner column" in p for p in problems)
    assert any("has no Due column" in p for p in problems)


def test_every_bad_row_is_reported_individually():
    bad = replace_row("| platform-team | 2026-02-01 |", "| TBD | TBD |").replace(
        "| sre-team | 2026-02-15 |", "| TBD | 2026-02-15 |"
    )
    problems = postmortem.lint(bad)
    assert sorted(p.split(": ", 1)[1] for p in problems) == [
        "action item AI-1 has no due date",
        "action item AI-1 has no owner role",
        "action item AI-2 has no owner role",
    ]


def test_pipes_escaped_in_cells_do_not_shift_columns():
    row = replace_row(
        "| Add a PodDisruptionBudget (minAvailable 2) for shop-api |",
        "| Add a budget \\| keep 2 pods |",
    )
    assert postmortem.lint(row) == []


def test_lint_accepts_generated_postmortems_for_all_outcomes():
    experiment = json.loads((GOLDEN_DIR / "pod_kill_checkout.json").read_text(encoding="utf-8"))
    for outcome in postmortem.OUTCOMES:
        experiment["outcome"] = outcome
        assert postmortem.lint(postmortem.render(postmortem.from_experiment(experiment))) == []
