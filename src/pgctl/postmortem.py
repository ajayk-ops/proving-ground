"""Blameless postmortems from chaos-experiment results, plus a linter that keeps them blameless.

Pipeline: experiment-result JSON -> :func:`from_experiment` (deterministic data dict) ->
:func:`render` (Markdown) -> :func:`lint` (structure, quantified impact, owned and dated action
items, and blame language).  Nothing here calls a model: a postmortem draft must be reproducible
from its evidence, and a reviewer (human or agent) improves the draft afterwards.

Lint is a heuristic safety net, not a judge.  A line that is flagged wrongly can carry the HTML
comment ``<!-- blameless-ok -->`` to be skipped; ``render`` neutralises ``<`` in every value it
interpolates, so experiment data cannot smuggle that marker in.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

REQUIRED_SECTIONS = (
    "Summary",
    "Impact",
    "Timeline",
    "Detection",
    "Contributing factors",
    "What went well",
    "What went wrong",
    "Where we got lucky",
    "Action items",
    "Lessons learned",
)
ACTION_TYPES = ("prevent", "detect", "mitigate", "process")
OUTCOMES = ("hypothesis_confirmed", "hypothesis_refuted", "aborted")
_OUTCOME_PHRASE = {
    "hypothesis_confirmed": "the hypothesis was confirmed",
    "hypothesis_refuted": "the hypothesis was refuted",
    "aborted": "the experiment was aborted before the hypothesis could be evaluated",
}

MAX_INPUT_BYTES = 1_048_576
MAX_ITEMS = 500
MAX_TEXT_CHARS = 2000
SUPPRESS_MARKER = "<!-- blameless-ok -->"

_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_DETECTION_RE = re.compile(r"\b(?:alert\w*|alarm\w*|paged|paging|detect\w*|fired)\b", re.I)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MISSING_CELL = {"", "-", "--", "—", "tbd", "tba", "none", "n/a", "na", "unassigned", "?"}
_WORD = r"[A-Z][a-z]{2,}"
# Capitalised words that name teams, products or components rather than people; a "by <Two
# Words>" match containing one of them is a system attribution, not a person.
_SYSTEM_WORDS = frozenset(
    {
        "Team",
        "Board",
        "Group",
        "Mesh",
        "Pipeline",
        "Gateway",
        "Service",
        "Controller",
        "Operator",
        "Cluster",
        "Monitor",
        "Manager",
        "Engine",
        "Server",
        "Proxy",
        "Registry",
        "Platform",
        "Chaos",
        "Azure",
        "Argo",
        "Application",
        "Change",
        "Load",
        "Kubernetes",
        "Prometheus",
        "Terraform",
        "Alertmanager",
        "Grafana",
        "Docker",
        "Github",
        "Helm",
        "Release",
        "Review",
    }
)
# "fault" is also SRE vocabulary (fault tolerance, fault injection, fault domain), so those
# compounds are excluded before "fault" is read as an accusation.
_FAULT = (
    r"(?:fault(?!\s+(?:tolerance|injection|domain|isolation|model|zone|tree)\b)|mistake|negligence)"
)
_BLAME_LABEL = "assigns blame"
_BLAME_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(pattern, re.I), label)
    for pattern, label in (
        (r"\b(?:human|operator|user|pilot|engineer|developer) error\b", "blames error by a person"),
        (
            r"\b(?:careless\w*|negligen\w+|incompeten\w+|sloppy|lazy|stupid|idiot\w*)\b",
            "judgemental",
        ),
        (r"\b(?:reckless\w*|irresponsible)\b", "judgemental"),
        (r"\bshould(?: not|n't)? have known\b", "hindsight judgement"),
        (rf"\b{_FAULT} of\b|\b\w+'s {_FAULT}", "assigns fault to a person"),
        (rf"\b(?:his|her|their|your) {_FAULT}", "assigns fault to a person"),
        (r"\bfat[- ]?finger\w*", "blames a person's slip"),
        (r"\b(?:forgot|neglected) to\b", "blames a person's lapse"),
        (r"\b(?:to blame|blamed|blames)\b", _BLAME_LABEL),
    )
]
_NEGATED_BLAME = re.compile(r"\b(?:no|not|never|without|n't)\b[^.]*\bblam", re.I)
_ATTRIBUTION_LABEL = "possible named-individual attribution"
_INDIVIDUAL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?<![\w.])@[A-Za-z][A-Za-z0-9_-]+"), "@mention identifies an individual"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "email address identifies an individual"),
    (
        re.compile(
            r"\b(?i:caused|introduced|triggered|broken|approved|merged|pushed|deployed|written"
            rf"|authored|missed|ignored|overlooked) by (?P<who>{_WORD} {_WORD})\b"
        ),
        _ATTRIBUTION_LABEL,
    ),
    (
        re.compile(
            rf"\b(?P<who>{_WORD}(?: {_WORD})?) "
            r"(?:forgot|neglected|messed up|screwed up|fat[- ]fingered)\b"
        ),
        _ATTRIBUTION_LABEL,
    ),
]
_QUANTITY_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|ms\b|s\b|sec\w*|min\w*|h\b|hours?\b|requests?\b|users?\b|errors?\b)",
    re.I,
)
_BUDGET_RE = re.compile(r"budget[^.\n]*\d+(?:\.\d+)?\s*%|\d+(?:\.\d+)?\s*%[^.\n]*budget", re.I)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


# --------------------------------------------------------------------------------------
# Input handling
# --------------------------------------------------------------------------------------


def _text(value: Any, field: str, *, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"{field} must be a non-empty string, got {value!r}")
    if len(value) > MAX_TEXT_CHARS:
        raise ValueError(f"{field} is longer than {MAX_TEXT_CHARS} characters")
    return " ".join(value.split())


def _number(value: Any, field: str, upper: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a non-negative number, got {value!r}")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{field} must be a non-negative number, got {value!r}")
    if upper is not None and value > upper:
        raise ValueError(f"{field} must be at most {upper}, got {value!r}")
    return float(value)


def _list(value: Any, field: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise ValueError(f"{field} must be a list of at most {MAX_ITEMS} items")
    return value


def _parse_utc(value: Any, field: str) -> datetime:
    """Parse an ISO-8601 timestamp that carries its zone; naive times are ambiguous, so rejected."""
    text = _text(value, field)
    try:
        # Python 3.10's fromisoformat does not accept the trailing "Z".
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError as exc:
        raise ValueError(f"{field} is not an ISO-8601 timestamp: {text!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} needs a UTC offset or 'Z': {text!r}")
    return parsed.astimezone(UTC)


def _stamp(moment: datetime) -> str:
    return moment.strftime(_TIME_FORMAT)


def _pct(ratio: float) -> str:
    return f"{round(ratio * 100, 6):g}"


def _threshold_pct(steady_state: dict[str, Any]) -> float | None:
    """First percentage in the steady-state threshold text, e.g. 'error ratio < 0.1% over 5m'."""
    match = _PERCENT_RE.search(str(steady_state.get("threshold", "")))
    return float(match.group(1)) if match else None


# --------------------------------------------------------------------------------------
# Experiment result -> postmortem data
# --------------------------------------------------------------------------------------


def _timeline(result: dict[str, Any], start: datetime, end: datetime) -> list[dict[str, Any]]:
    events = [
        {
            "time": _parse_utc(
                obs.get("time") if isinstance(obs, dict) else None, "observation time"
            ),
            "event": _text(
                obs.get("event") if isinstance(obs, dict) else None, "observation event"
            ),
        }
        for obs in _list(result.get("observations"), "observations")
    ]
    events.sort(key=lambda item: item["time"])
    injected = _text(result.get("injected"), "injected", required=False)
    opening = f"Experiment started: {injected}" if injected else "Experiment started"
    bookends = [
        {"time": start, "event": opening},
        {"time": end, "event": f"Experiment ended ({result['outcome'].replace('_', ' ')})"},
    ]
    merged = [bookends[0], *events, bookends[1]]
    return [
        {"time": _stamp(item["time"]), "event": item["event"], "_at": item["time"]}
        for item in merged
    ]


def _detection(timeline: list[dict[str, Any]], start: datetime) -> dict[str, Any]:
    signal = next((item for item in timeline[1:-1] if _DETECTION_RE.search(item["event"])), None)
    if signal is None:
        return {
            "detected": False,
            "first_signal": None,
            "time_to_detect_seconds": None,
            "statement": (
                "No observation in the experiment record shows monitoring detecting the injected "
                "fault. Detection is unproven until an alert is seen to fire."
            ),
        }
    seconds = max(0, int((signal["_at"] - start).total_seconds()))
    return {
        "detected": True,
        "first_signal": {"time": signal["time"], "event": signal["event"]},
        "time_to_detect_seconds": seconds,
        "statement": (
            f"The first detection signal was '{signal['event']}' at {signal['time']}, "
            f"{seconds} seconds after the experiment started."
        ),
    }


def _action_items(result: dict[str, Any]) -> list[dict[str, str]]:
    items = []
    for index, raw in enumerate(_list(result.get("follow_ups"), "follow_ups"), start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"follow_ups[{index - 1}] must be a mapping")
        kind = _text(raw.get("type"), f"follow_ups[{index - 1}].type")
        if kind not in ACTION_TYPES:
            raise ValueError(
                f"follow_ups[{index - 1}].type must be one of {ACTION_TYPES}, got {kind!r}"
            )
        items.append(
            {
                "id": _text(raw.get("id", f"AI-{index}"), "follow-up id"),
                "type": kind,
                "summary": _text(raw.get("summary"), f"follow_ups[{index - 1}].summary"),
                "owner_role": _text(raw.get("owner_role"), "owner_role", required=False),
                "due": _text(raw.get("due"), "due", required=False),
                "priority": _text(raw.get("priority"), "priority", required=False),
            }
        )
    return items


def _assessment(
    outcome: str, peak_pct: float, threshold: float | None, budget_pct: float, minutes: float
) -> tuple[list[str], list[str]]:
    """What the recorded numbers support saying went well and went wrong; nothing speculative."""
    well = [
        f"The experiment was time-boxed: customer-visible impact lasted {minutes:g} minutes and "
        f"spent {budget_pct:g}% of the SLO error budget."
    ]
    wrong: list[str] = []
    if threshold is not None and peak_pct > threshold:
        wrong.append(
            f"Peak error ratio {peak_pct:g}% exceeded the steady-state threshold of {threshold:g}%."
        )
    elif threshold is not None:
        well.append(f"Peak error ratio {peak_pct:g}% stayed within the {threshold:g}% threshold.")
    if outcome == "hypothesis_confirmed":
        well.append("The steady-state hypothesis held under the injected fault.")
    elif outcome == "hypothesis_refuted":
        wrong.append("The steady-state hypothesis was refuted by the injected fault.")
    else:
        wrong.append("The experiment was aborted, so the hypothesis is neither proven nor refuted.")
    return well, wrong


def _lessons(
    outcome: str, injected: str, actions: list[dict[str, str]], experiment: str
) -> list[str]:
    fault = f" under '{injected}'" if injected else ""
    lessons = {
        "hypothesis_confirmed": (
            f"The resilience claim held{fault}. Re-run after material changes (deploys, scaling "
            "or probe configuration) so the evidence stays current."
        ),
        "hypothesis_refuted": (
            f"The resilience claim did not hold{fault}; treat it as unproven until the action "
            "items below are done and the experiment is re-run."
        ),
        "aborted": (
            "The claim is neither proven nor refuted. Review the abort criteria and rerun with a "
            "smaller blast radius if needed."
        ),
    }[outcome]
    lines = [lessons]
    if actions:
        ids = ", ".join(item["id"] for item in actions)
        lines.append(
            f"Verify {ids} by re-running experiment '{experiment}' and recording the result."
        )
    return lines


def from_experiment(result: dict[str, Any]) -> dict[str, Any]:
    """Build a postmortem data dict from a chaos experiment result JSON object.

    Expected keys: ``experiment``, ``service``, ``outcome``, ``started``, ``ended``, ``impact``
    (peak_error_ratio, duration_minutes, slo_budget_consumed_pct); optional ``hypothesis``,
    ``steady_state``, ``injected``, ``observations``, ``findings``, ``follow_ups``, ``synthetic``.
    Everything derived (detection, what went well/wrong, lessons) comes from those fields alone, so
    the same result always yields the same draft.
    """
    if not isinstance(result, dict):
        raise ValueError("experiment result must be a JSON object")
    experiment = _text(result.get("experiment"), "experiment")
    service = _text(result.get("service"), "service")
    outcome = result.get("outcome")
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")
    start = _parse_utc(result.get("started"), "started")
    end = _parse_utc(result.get("ended"), "ended")
    if end < start:
        raise ValueError("ended is earlier than started")
    impact = result.get("impact")
    if not isinstance(impact, dict):
        raise ValueError(
            "impact must be an object with peak_error_ratio, duration_minutes, "
            "slo_budget_consumed_pct"
        )
    peak = _number(impact.get("peak_error_ratio"), "impact.peak_error_ratio", upper=1)
    minutes = _number(impact.get("duration_minutes"), "impact.duration_minutes")
    budget = _number(impact.get("slo_budget_consumed_pct"), "impact.slo_budget_consumed_pct")
    steady = result.get("steady_state") if isinstance(result.get("steady_state"), dict) else {}
    slo = _text(steady.get("slo"), "steady_state.slo", required=False)
    threshold_text = _text(steady.get("threshold"), "steady_state.threshold", required=False)
    injected = _text(result.get("injected"), "injected", required=False)
    hypothesis = _text(result.get("hypothesis"), "hypothesis", required=False)

    timeline = _timeline(result, start, end)
    actions = _action_items(result)
    well, wrong = _assessment(outcome, peak * 100, _threshold_pct(steady), budget, minutes)
    detection = _detection(timeline, start)
    if detection["detected"]:
        well.append(
            f"A detection signal appeared {detection['time_to_detect_seconds']} seconds in."
        )
    else:
        wrong.append("No detection signal was recorded during the experiment.")
    wrong = wrong or ["Nothing in the experiment record contradicted expectations."]
    findings = [_text(item, "finding") for item in _list(result.get("findings"), "findings")]
    duration = (end - start).total_seconds() / 60
    summary = (
        f"Chaos experiment '{experiment}' ran against '{service}' from {_stamp(start)} to "
        f"{_stamp(end)} UTC ({duration:g} minutes); {_OUTCOME_PHRASE[outcome]}."
    )
    if injected:
        summary += f" Injected fault: {injected}."
    if hypothesis:
        summary += f" Hypothesis: {hypothesis}"
    return {
        "title": f"Postmortem: {experiment} on {service}",
        "service": service,
        "experiment": experiment,
        "synthetic": result.get("synthetic") is True,
        "status": "draft",
        "summary": summary,
        "impact": {
            "slo": slo,
            "steady_state": threshold_text,
            "peak_error_ratio": peak,
            "duration_minutes": minutes,
            "slo_budget_consumed_pct": budget,
        },
        "timeline": [{"time": item["time"], "event": item["event"]} for item in timeline],
        "detection": detection,
        "contributing_factors": findings
        or ["No contributing factors were recorded in the experiment result."],
        "went_well": well,
        "went_wrong": wrong,
        "lucky": [
            "Nothing recorded. The experiment result cannot show what limited impact by chance; "
            "add items during review."
        ],
        "action_items": actions,
        "lessons": _lessons(outcome, injected, actions, experiment),
    }


# --------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------


def _inline(value: Any) -> str:
    """One-line, markup-neutral text: no newlines (cannot forge headings), no raw ``<``."""
    return " ".join(str(value).split()).replace("<", "&lt;")


def _cell(value: Any) -> str:
    return _inline(value).replace("|", "\\|") or "—"


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {_inline(item)}" for item in items)


def _require(data: dict[str, Any], key: str) -> Any:
    if key not in data:
        raise ValueError(f"postmortem data is missing '{key}'")
    return data[key]


def _impact_lines(impact: dict[str, Any]) -> list[str]:
    slo = f" ({_inline(impact['slo'])})" if impact.get("slo") else ""
    lines = [
        f"- **SLO error budget consumed:** {impact['slo_budget_consumed_pct']:g}%{slo}",
        f"- **Peak error ratio:** {_pct(impact['peak_error_ratio'])}%",
        f"- **Customer-visible duration:** {impact['duration_minutes']:g} minutes",
    ]
    if impact.get("steady_state"):
        lines.append(f"- **Steady-state definition:** {_inline(impact['steady_state'])}")
    return lines


def render(data: dict[str, Any]) -> str:
    """Render postmortem data as blameless Markdown with every section ``lint`` requires."""
    impact = _require(data, "impact")
    service, experiment = _require(data, "service"), _require(data, "experiment")
    banner = [
        "> Blameless review: it examines systems, processes and decisions, never individuals."
    ]
    if data.get("synthetic"):
        banner.append("> Synthetic example generated from a fictional experiment result.")
    timeline = ["| Time (UTC) | Event |", "| --- | --- |"]
    timeline += [
        f"| {_cell(item['time'])} | {_cell(item['event'])} |" for item in _require(data, "timeline")
    ]
    actions = [
        "| ID | Type | Owner (role) | Due | Priority | Summary |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    actions += [
        f"| {_cell(item['id'])} | {_cell(item['type'])} | {_cell(item['owner_role'])} | "
        f"{_cell(item['due'])} | {_cell(item['priority'])} | {_cell(item['summary'])} |"
        for item in _require(data, "action_items")
    ]
    sections = [
        f"# {_inline(_require(data, 'title'))}",
        "\n".join(banner),
        f"**Status:** {_inline(data.get('status', 'draft'))} | **Service:** {_inline(service)} | "
        f"**Experiment:** {_inline(experiment)}",
        f"## Summary\n\n{_inline(_require(data, 'summary'))}",
        "## Impact\n\n" + "\n".join(_impact_lines(impact)),
        "## Timeline (UTC)\n\n" + "\n".join(timeline),
        f"## Detection\n\n{_inline(_require(data, 'detection')['statement'])}",
        "## Contributing factors\n\n" + _bullets(_require(data, "contributing_factors")),
        "## What went well\n\n" + _bullets(_require(data, "went_well")),
        "## What went wrong\n\n" + _bullets(_require(data, "went_wrong")),
        "## Where we got lucky\n\n" + _bullets(_require(data, "lucky")),
        "## Action items\n\n" + "\n".join(actions),
        "## Lessons learned\n\n" + _bullets(_require(data, "lessons")),
    ]
    return "\n\n".join(sections) + "\n"


# --------------------------------------------------------------------------------------
# Linting
# --------------------------------------------------------------------------------------


def _outside_code(lines: list[str]) -> list[tuple[int, str]]:
    """(1-based line number, text) for every line that is not inside a fenced code block."""
    kept, fence = [], None
    for number, line in enumerate(lines, start=1):
        match = _FENCE_RE.match(line)
        if match:
            fence = None if fence == match.group(1) else (fence or match.group(1))
        elif fence is None:
            kept.append((number, line))
    return kept


def _sections(lines: list[tuple[int, str]]) -> dict[str, tuple[int, list[tuple[int, str]]]]:
    """Map lower-cased heading text to (heading line, body lines); first occurrence wins."""
    found: dict[str, tuple[int, list[tuple[int, str]]]] = {}
    current: list[tuple[int, str]] | None = None
    for number, line in lines:
        heading = _HEADING_RE.match(line)
        if heading is None:
            if current is not None:
                current.append((number, line))
            continue
        key = heading.group(2).lower()
        current = None if key in found else found.setdefault(key, (number, []))[1]
    return found


def _find_section(
    sections: dict[str, tuple[int, list[tuple[int, str]]]], name: str
) -> tuple[int, list[tuple[int, str]]] | None:
    wanted = name.lower()
    return next((value for key, value in sections.items() if key.startswith(wanted)), None)


def _split_row(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


def _cell_at(cells: list[str], column: int | None) -> str:
    return cells[column].strip() if column is not None and column < len(cells) else ""


def _lint_actions(section: tuple[int, list[tuple[int, str]]]) -> list[str]:
    heading_line, body = section
    rows = [(n, _split_row(text)) for n, text in body if text.strip().startswith("|")]
    rows = [(n, cells) for n, cells in rows if not all(set(c) <= set("-: ") for c in cells)]
    if len(rows) < 2:
        return [f"line {heading_line}: Action items lists no items; every postmortem needs one"]
    header = [cell.lower() for cell in rows[0][1]]

    def column(prefix: str) -> int | None:
        return next((i for i, name in enumerate(header) if name.startswith(prefix)), None)

    owner_col, due_col, type_col, id_col = (
        column("owner"),
        column("due"),
        column("type"),
        column("id"),
    )
    problems = [
        f"line {rows[0][0]}: Action items table has no {label} column"
        for label, col in (("Owner", owner_col), ("Due", due_col))
        if col is None
    ]
    for number, cells in rows[1:]:
        ident = _cell_at(cells, id_col) or f"at line {number}"
        who = f"line {number}: action item {ident}"
        if owner_col is not None and _cell_at(cells, owner_col).lower() in _MISSING_CELL:
            problems.append(f"{who} has no owner role")
        due = _cell_at(cells, due_col)
        if due_col is not None and due.lower() in _MISSING_CELL:
            problems.append(f"{who} has no due date")
        elif due_col is not None and not _valid_date(due):
            problems.append(f"{who} has due date {due!r}, expected YYYY-MM-DD")
        kind = _cell_at(cells, type_col)
        if type_col is not None and kind.lower() not in ACTION_TYPES:
            problems.append(f"{who} has type {kind!r}, expected one of {', '.join(ACTION_TYPES)}")
    return problems


def _valid_date(text: str) -> bool:
    if not _ISO_DATE_RE.match(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _lint_impact(section: tuple[int, list[tuple[int, str]]]) -> list[str]:
    heading_line, body = section
    text = "\n".join(line for _, line in body)
    problems = []
    if not _QUANTITY_RE.search(text):
        problems.append(
            f"line {heading_line}: Impact is not quantified (give durations, error rates or counts)"
        )
    if not _BUDGET_RE.search(text):
        problems.append(
            f"line {heading_line}: Impact does not state SLO error budget consumed (percent)"
        )
    return problems


def _names_a_system(match: re.Match[str]) -> bool:
    who = match.groupdict().get("who")
    return who is not None and not _SYSTEM_WORDS.isdisjoint(who.split())


def _lint_language(lines: list[tuple[int, str]]) -> list[str]:
    problems = []
    for number, line in lines:
        if SUPPRESS_MARKER in line:
            continue
        for pattern, label in _BLAME_PATTERNS:
            match = pattern.search(line)
            # "No individual is blamed" is the opposite of blame, so negated mentions pass.
            if match and not (label == _BLAME_LABEL and _NEGATED_BLAME.search(line)):
                problems.append(
                    f"line {number}: blame language {match.group(0)!r} ({label}); describe the "
                    "system condition instead"
                )
        for pattern, label in _INDIVIDUAL_PATTERNS:
            match = pattern.search(line)
            if match and not _names_a_system(match):
                problems.append(
                    f"line {number}: {label} ({match.group(0)!r}); refer to roles, teams or systems"
                )
    return problems


def lint(markdown: str) -> list[str]:
    """Violations that make a postmortem non-blameless, unquantified or unactionable.

    Checks, in report order: required sections present; Impact quantified with an error-budget
    percentage; every action item has an owner role, a valid due date and a known type; and no
    blame language or individual identifiers outside fenced code.  An empty list means clean.
    """
    visible = _outside_code(markdown.splitlines())
    sections = _sections(visible)
    problems = [
        f"missing required section: {name}"
        for name in REQUIRED_SECTIONS
        if _find_section(sections, name) is None
    ]
    impact = _find_section(sections, "Impact")
    if impact is not None:
        problems += _lint_impact(impact)
    actions = _find_section(sections, "Action items")
    if actions is not None:
        problems += _lint_actions(actions)
    return problems + _lint_language(visible)


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def _read_limited(path: str) -> str:
    target = Path(path)
    if target.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError(f"{target} is larger than {MAX_INPUT_BYTES} bytes")
    return target.read_text(encoding="utf-8")


def _cmd_new(args: argparse.Namespace) -> int:
    try:
        result = json.loads(_read_limited(args.from_experiment))
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"{args.from_experiment} is not valid JSON: {exc}") from exc
    markdown = render(from_experiment(result))
    if args.out:
        Path(args.out).write_text(markdown, encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(markdown)
    return 0


def _cmd_lint(args: argparse.Namespace) -> int:
    problems = lint(_read_limited(args.file))
    if args.format == "json":
        print(json.dumps({"file": args.file, "violations": problems}, indent=2))
    elif problems:
        for problem in problems:
            print(f"{args.file}: {problem}")
        print(f"{len(problems)} violation(s)", file=sys.stderr)
    else:
        print(f"{args.file}: ok")
    return 1 if problems else 0


def _guard(handler: Any) -> Any:
    def wrapped(args: argparse.Namespace) -> int:
        try:
            return handler(args)
        except (ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    return wrapped


def register(subparsers: Any) -> None:
    """Add the ``postmortem`` command group (new, lint)."""
    group = subparsers.add_parser("postmortem", help="blameless postmortems from experiments")
    commands = group.add_subparsers(dest="postmortem_command", required=True, metavar="COMMAND")

    new = commands.add_parser("new", help="draft a postmortem from an experiment result JSON")
    new.add_argument("--from-experiment", required=True, metavar="RESULT.json")
    new.add_argument("--out", metavar="FILE", help="write Markdown here instead of stdout")
    new.set_defaults(func=_guard(_cmd_new))

    check = commands.add_parser("lint", help="check a postmortem for blame, structure and owners")
    check.add_argument("file")
    check.add_argument("--format", choices=("text", "json"), default="text")
    check.set_defaults(func=_guard(_cmd_lint))
