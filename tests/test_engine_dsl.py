"""The rule DSL: path language, operators, three-valued logic and rule-file validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from pgctl.api import assess
from pgctl.engine import evaluate
from pgctl.models import EvidenceSet, LineMap, Resource, RuleError, SourceFile
from pgctl.rules import apply_op, load_rules, mask_excerpt, parse_rule, split_root
from pgctl.util import MISSING, WILDCARD, PathSyntaxError, parse_path, resolve

# --- path language --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "tokens"),
    [
        ("a.b.c", ("a", "b", "c")),
        ("a[*].b", ("a", WILDCARD, "b")),
        ("jobs.*.steps[*]", ("jobs", WILDCARD, "steps", WILDCARD)),
        ('labels["app.kubernetes.io/name"]', ("labels", "app.kubernetes.io/name")),
        ("items[0].x[-1]", ("items", 0, "x", -1)),
        ("cost-center", ("cost-center",)),
        ("", ()),
    ],
)
def test_parse_path(expr: str, tokens: tuple[Any, ...]) -> None:
    assert parse_path(expr) == tokens


@pytest.mark.parametrize("expr", ["a..b", "a.", "a[", "a[b]", 'a["x]'])
def test_parse_path_rejects_malformed_expressions(expr: str) -> None:
    with pytest.raises(PathSyntaxError):
        parse_path(expr)


def test_split_root() -> None:
    assert split_root("$pod.containers[*]") == ("$pod", "containers[*]")
    assert split_root("$meta.actions") == ("$meta", "actions")
    assert split_root("plain.path") == (None, "plain.path")
    assert split_root("$root") == ("$root", "")


def test_resolve_fans_out_and_reports_misses_with_the_deepest_existing_path() -> None:
    doc = {"c": [{"n": "a", "sc": {"x": 1}}, {"n": "b"}]}
    found = resolve(doc, parse_path("c[*].sc.x"))
    assert [(m.path, m.value) for m in found] == [
        (("c", 0, "sc", "x"), 1),
        (("c", 1), MISSING),
    ]
    assert resolve({}, parse_path("a[*].b"))[0].missing
    assert resolve({"a": []}, parse_path("a[*]"))[0].missing  # empty list = one miss
    assert resolve({"a": [1]}, parse_path("a[5]"))[0].want == ("a", 5)


# --- operators ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("op", "expected", "value", "result"),
    [
        ("equals", True, True, True),
        ("equals", True, 1, False),  # bool is not an int
        ("equals", 0, False, False),
        ("equals", "x", MISSING, False),
        ("exists", True, 0, True),
        ("exists", True, None, False),
        ("exists", False, MISSING, True),
        ("absent", True, MISSING, True),
        ("absent", True, "x", False),
        ("gte", 2, 2, True),
        ("gte", 2, 1, False),
        ("gte", 2, "3", False),
        ("lte", 1, 1.0, True),
        ("gt", 0, 0, False),
        ("lt", 5, 4, True),
        ("in", ["a", "b"], "b", True),
        ("in", [1], True, False),
        ("matches", "^a.c$", "abc", True),
        ("matches", "^a.c$", 5, False),
        ("matches", "x", "y" * 5000, False),  # values over the length cap never reach the regex
        ("contains", "ALL", ["ALL", "X"], True),
        ("contains", "ell", "hello", True),
        ("contains", "k", {"k": 1}, True),
        ("contains", "x", 5, False),
        ("has_keys", ["a", "b"], {"a": 1, "b": 2}, True),
        ("has_keys", ["a", "z"], {"a": 1}, False),
    ],
)
def test_operators(op: str, expected: Any, value: Any, result: bool) -> None:
    assert apply_op(op, expected, value) is result


def test_unknown_operator_is_rejected() -> None:
    with pytest.raises(RuleError):
        apply_op("approximately", 1, 1)


# --- evaluation with synthetic resources -----------------------------------------------


def _resource(rtype: str, data: Any, unknown: Any = None, kind: str = "kubernetes") -> Resource:
    src = SourceFile("x.yaml", kind, "0" * 64, ("line1", "line2"))
    lines = LineMap()
    lines.set((), 1)
    return Resource(kind, rtype, "r", data, src, lines, unknown=unknown)


def _rule(check: dict[str, Any], **extra: Any) -> Any:
    raw = {
        "id": "T-001",
        "title": "t",
        "pillar": "security",
        "severity": "low",
        "rationale": "r",
        "remediation": "m",
        "references": ["https://example.com/x"],
        "requires": ["kubernetes"],
        "question": "q?",
        "select": {"kind": "Thing"},
        "check": check,
        **extra,
    }
    return parse_rule(raw, "test")


def _status(check: dict[str, Any], data: Any, unknown: Any = None, **extra: Any) -> str:
    evidence = EvidenceSet(resources=[_resource("Thing", data, unknown)])
    findings, _ = evaluate([_rule(check, **extra)], evidence)
    return findings[0].status


def test_combinators_and_default() -> None:
    data = {"a": 1, "b": 2}
    assert _status({"all": [{"path": "a", "equals": 1}, {"path": "b", "gte": 2}]}, data) == "pass"
    assert _status({"all": [{"path": "a", "equals": 1}, {"path": "b", "gte": 3}]}, data) == "fail"
    assert (
        _status({"any": [{"path": "a", "equals": 9}, {"path": "b", "equals": 2}]}, data) == "pass"
    )
    assert _status({"not": {"path": "a", "equals": 9}}, data) == "pass"
    assert _status({"path": "missing", "gte": 5, "default": 7}, data) == "pass"
    assert _status({"path": "a", "gte": 1, "lte": 0}, data) == "fail"  # all ops must hold


def test_quantifiers_over_wildcards() -> None:
    data = {"xs": [{"v": 1}, {"v": 2}, {}]}
    assert _status({"path": "xs[*].v", "gte": 1}, data) == "fail"  # one item has no v
    assert _status({"path": "xs[*].v", "gte": 2, "quantifier": "any"}, data) == "pass"
    assert _status({"path": "xs[*].v", "exists": True, "quantifier": "any"}, data) == "pass"


def test_for_each_checks_every_subject_and_skips_inapplicable_resources() -> None:
    data = {"cs": [{"name": "a", "ok": True}, {"name": "b", "ok": False}]}
    rule = {"path": "ok", "equals": True}
    assert _status(rule, data, for_each=["cs[*]"]) == "fail"
    assert _status(rule, data, for_each=["cs[*]"], where={"path": "name", "equals": "a"}) == "pass"
    evidence = EvidenceSet(resources=[_resource("Thing", {"cs": []})])
    findings, na = evaluate([_rule(rule, for_each=["cs[*]"])], evidence)
    assert findings == []
    assert na == ["T-001"]


def test_when_gate_makes_rule_not_applicable() -> None:
    evidence = EvidenceSet(resources=[_resource("Thing", {"a": 1})])
    gated = _rule({"path": "a", "equals": 2}, when={"path": "a", "equals": 99})
    findings, na = evaluate([gated], evidence)
    assert findings == []
    assert na == ["T-001"]


def test_unknown_values_become_open_questions_not_guesses() -> None:
    check = {"path": "tls", "equals": "TLS1_2"}
    data: dict[str, Any] = {}
    assert _status(check, data, unknown={"tls": True}) == "open_question"
    assert _status(check, data, unknown={"other": True}) == "fail"
    assert _status(check, {"tls": "TLS1_0"}, unknown={"tls": False}) == "fail"
    # unknown inside `all` with a definite failure elsewhere is still a failure
    both = {"all": [check, {"path": "x", "equals": 1}]}
    assert _status(both, {"x": 2}, unknown={"tls": True}) == "fail"


def test_missing_default_is_reported_honestly_in_the_note() -> None:
    evidence = EvidenceSet(resources=[_resource("Thing", {})])
    rule = _rule({"path": "retention", "gte": 7, "default": 90})
    (finding,), _ = evaluate([rule], evidence)
    assert finding.status == "pass"
    assert "default 90 assumed" in (finding.evidence[0].note or "")


def test_synthesised_excerpt_when_there_is_no_source_line() -> None:
    evidence = EvidenceSet(resources=[_resource("Thing", {"k": "v"})])
    (finding,), _ = evaluate([_rule({"path": "k", "equals": "v"})], evidence)
    assert finding.evidence[0].line == 1
    assert finding.evidence[0].excerpt == "line1"


@pytest.mark.parametrize(
    ("line", "masked"),
    [
        ("ENV DB_PASSWORD=hunter2", "ENV DB_PASSWORD=<redacted>"),
        ("  value: s3cr3t", "  value: <redacted>"),
        ("- name: DB_PASSWORD", "- name: DB_PASSWORD"),
        ("ENV DB_PASSWORD hunter2", "ENV DB_PASSWORD <redacted>"),
    ],
)
def test_mask_excerpt_hides_values_but_keeps_names(line: str, masked: str) -> None:
    assert mask_excerpt(line) == masked


# --- rule files ------------------------------------------------------------------------

VALID: dict[str, Any] = {
    "id": "X-001",
    "title": "t",
    "pillar": "cost",
    "severity": "low",
    "rationale": "r",
    "remediation": "m",
    "references": ["https://example.com"],
    "requires": ["kubernetes"],
    "question": "q",
    "select": {"kind": "Thing"},
    "check": {"path": "a", "exists": True},
}


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"id": "bad id"}, "'id' must look like"),
        ({"pillar": "speed"}, "'pillar'"),
        ({"severity": "urgent"}, "'severity'"),
        ({"requires": ["cloud"]}, "'requires'"),
        ({"references": ["http://insecure.example"]}, "https URLs"),
        ({"references": []}, "https URLs"),
        ({"title": ""}, "'title' is required"),
        ({"surprise": 1}, "unknown key"),
        ({"python": "x"}, "exactly one of"),
        ({"check": {"path": "a"}}, "needs one of"),
        ({"check": {"path": "a", "approx": 1}}, "unknown predicate key"),
        ({"check": {"path": "a", "matches": "("}}, "invalid regex"),
        ({"check": {"path": "a", "gte": "x"}}, "needs a number"),
        ({"check": {"path": "a", "in": "x"}}, "needs a list"),
        ({"check": {"path": "a..b", "exists": True}}, "empty segment"),
        ({"check": {"path": "$nope.a", "exists": True}}, "unknown path root"),
        ({"check": {"path": "$service.a", "exists": True}}, "must include 'service'"),
        ({"check": {"all": []}}, "non-empty list"),
        ({"check": {"all": [{"path": "a", "exists": True}], "not": {}}}, "cannot be mixed"),
        ({"check": {"path": "a", "exists": True, "quantifier": "most"}}, "quantifier"),
        ({"select": {"kind": "@nope"}}, "unknown selector group"),
        ({"select": {}}, "needs 'kind'"),
        ({"select": {"kind": "T", "colour": 1}}, "unknown select key"),
        ({"select": {"type_matches": "("}}, "invalid type_matches"),
        ({"where": {"path": "a", "exists": True}}, "only makes sense"),
        ({"for_each": [5]}, "must be strings"),
    ],
)
def test_invalid_rules_fail_at_load_time_with_a_clear_message(
    patch: dict[str, Any], message: str
) -> None:
    raw = {**VALID, **patch}
    with pytest.raises(RuleError, match=message):
        parse_rule(raw, "test.yaml")


def test_python_rule_must_be_named_and_known_at_evaluation() -> None:
    raw = {k: v for k, v in VALID.items() if k not in {"check", "select"}}
    with pytest.raises(RuleError, match="must name a built-in check"):
        parse_rule({**raw, "python": 5}, "t")
    rule = parse_rule({**raw, "python": "does_not_exist"}, "t")
    with pytest.raises(RuleError, match="unknown python checks"):
        evaluate([rule], EvidenceSet())


def test_extra_rules_dir_adds_rules_and_rejects_duplicates(tmp_path: Path) -> None:
    (tmp_path / "mine.yaml").write_text(yaml.safe_dump({"rules": [VALID]}))
    assert "X-001" in {r.id for r in load_rules(str(tmp_path))}
    (tmp_path / "dup.yml").write_text(yaml.safe_dump({"rules": [{**VALID, "id": "K8S-SEC-001"}]}))
    with pytest.raises(RuleError, match="duplicate rule id K8S-SEC-001"):
        load_rules(str(tmp_path))


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("rules: [", "invalid YAML"),
        ("- just: a list\n", "top-level 'rules'"),
        ("rules: [5]", "must be a mapping"),
    ],
)
def test_malformed_rule_files_are_rejected(tmp_path: Path, content: str, message: str) -> None:
    (tmp_path / "bad.yaml").write_text(content)
    with pytest.raises(RuleError, match=message):
        load_rules(str(tmp_path))
    with pytest.raises(RuleError, match="not found"):
        load_rules(str(tmp_path / "missing"))


def test_user_rules_run_through_the_engine(tmp_path: Path) -> None:
    """A new rule needs no Python: this one is YAML only."""
    raw = {**VALID, "id": "X-002", "select": {"kind": "Namespace"}}
    raw["check"] = {"path": "metadata.labels.owner", "exists": True}
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "x.yaml").write_text(yaml.safe_dump({"rules": [raw]}))
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "ns.yaml").write_text("apiVersion: v1\nkind: Namespace\nmetadata: {name: a}\n")
    report = assess(str(tree), rules_dir=str(rules_dir))
    (finding,) = [f for f in report["findings"] if f["rule_id"] == "X-002"]
    assert finding["status"] == "fail"
    assert finding["evidence"][0]["excerpt"] == "metadata: {name: a}"
