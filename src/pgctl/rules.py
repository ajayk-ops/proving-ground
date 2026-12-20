"""Rule loading and the declarative rule DSL evaluator.

A rule is data (YAML) unless it needs to reason *across* resources, in which case it names a
Python check from ``PYTHON_RULES``. Rule files are only ever parsed with ``yaml.safe_load``;
a rules directory can add declarative rules and reference built-in Python checks by name,
but can never cause code to be imported or executed.

DSL cheat sheet (full reference: docs/evidence-model.md)::

    select:   {kind: [Deployment, "@workloads"], type_matches: "^azurerm_"}
    when:     <predicate>     # resource-level gate; false => rule not applicable
    for_each: ["$pod.containers[*]"]          # evaluate ``check`` once per subject
    where:    <predicate>     # drop subjects for which this is false
    check:    <predicate>

    predicate := {all: [p...]} | {any: [p...]} | {not: p}
               | {path: "a.b[*].c", <op>: value, quantifier: all|any, default: value}
    ops       := equals exists absent gte lte gt lt in matches contains has_keys

Predicates are three-valued (true / false / unknown). Unknown arises from Terraform values
that are only computed at apply time; an unknown result becomes an ``open_question``.
"""

from __future__ import annotations

import functools
import importlib.resources
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import yaml

from pgctl.models import (
    EVIDENCE_KINDS,
    PILLARS,
    SEVERITIES,
    EvidenceItem,
    EvidenceSet,
    Resource,
    Rule,
    RuleError,
)
from pgctl.util import (
    MAX_VALUE_CHARS,
    MISSING,
    Path,
    PathSyntaxError,
    PathToken,
    dig,
    is_number,
    is_within,
    parse_path,
    read_bounded,
    resolve,
    strict_equals,
    truncate,
)

OPS = frozenset(
    {
        "equals",
        "exists",
        "absent",
        "gte",
        "lte",
        "gt",
        "lt",
        "in",
        "matches",
        "contains",
        "has_keys",
    }
)
LEAF_KEYS = OPS | {"path", "quantifier", "default"}
COMBINATORS = frozenset({"all", "any", "not"})
MAX_PREDICATE_DEPTH = 8

# Where the pod spec / pod metadata live for each workload kind. ``$pod`` and ``$podmeta``
# in a rule path expand through this table so one rule covers every workload kind.
POD_SPEC_PATHS: dict[str, tuple[str, ...]] = {
    "Pod": ("spec",),
    "Deployment": ("spec", "template", "spec"),
    "StatefulSet": ("spec", "template", "spec"),
    "DaemonSet": ("spec", "template", "spec"),
    "ReplicaSet": ("spec", "template", "spec"),
    "ReplicationController": ("spec", "template", "spec"),
    "Job": ("spec", "template", "spec"),
    "CronJob": ("spec", "jobTemplate", "spec", "template", "spec"),
}
POD_META_PATHS: dict[str, tuple[str, ...]] = {
    kind: (*path[:-1], "metadata") if kind != "Pod" else ("metadata",)
    for kind, path in POD_SPEC_PATHS.items()
}
SELECTOR_GROUPS: dict[str, tuple[str, ...]] = {
    "@workloads": tuple(POD_SPEC_PATHS),
    "@long_running": ("Deployment", "StatefulSet", "DaemonSet"),
}

_RULE_ID = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-\d{3}$")
_RULE_KEYS = {
    "id", "title", "pillar", "severity", "rationale", "remediation", "references", "requires",
    "question", "select", "for_each", "where", "when", "check", "python", "redact",
}  # fmt: skip


# --- Loading --------------------------------------------------------------------------


def _require_str(raw: dict[str, Any], key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise RuleError(f"{where}: '{key}' is required and must be a non-empty string")
    return " ".join(value.split())


def _validate_predicate(pred: Any, where: str, uses: set[str], depth: int = 0) -> None:
    if depth > MAX_PREDICATE_DEPTH:
        raise RuleError(f"{where}: predicate nested deeper than {MAX_PREDICATE_DEPTH}")
    if not isinstance(pred, dict) or not pred:
        raise RuleError(f"{where}: a predicate must be a non-empty mapping")
    combinators = COMBINATORS & pred.keys()
    if combinators:
        if len(pred) != 1:
            raise RuleError(f"{where}: {sorted(combinators)[0]!r} cannot be mixed with other keys")
        (name,) = combinators
        children = pred[name] if name != "not" else [pred[name]]
        if not isinstance(children, list) or not children:
            raise RuleError(f"{where}: {name!r} needs a non-empty list of predicates")
        for child in children:
            _validate_predicate(child, where, uses, depth + 1)
        return
    unknown = set(pred) - LEAF_KEYS
    if unknown:
        raise RuleError(f"{where}: unknown predicate key(s) {sorted(unknown)}")
    path = pred.get("path")
    if not isinstance(path, str) or not path:
        raise RuleError(f"{where}: a leaf predicate needs a 'path'")
    if not (OPS & pred.keys()):
        raise RuleError(f"{where}: leaf predicate on {path!r} needs one of {sorted(OPS)}")
    if pred.get("quantifier", "all") not in {"all", "any"}:
        raise RuleError(f"{where}: quantifier must be 'all' or 'any'")
    _check_path(path, where, uses)
    if "matches" in pred:
        try:
            re.compile(pred["matches"])
        except (re.error, TypeError) as exc:
            raise RuleError(f"{where}: invalid regex {pred['matches']!r}: {exc}") from exc
    for key in ("in", "has_keys"):
        if key in pred and not isinstance(pred[key], list):
            raise RuleError(f"{where}: '{key}' needs a list")
    for key in ("gte", "lte", "gt", "lt"):
        if key in pred and not is_number(pred[key]):
            raise RuleError(f"{where}: '{key}' needs a number")


def _check_path(expr: str, where: str, uses: set[str]) -> None:
    root, rest = split_root(expr)
    if root:
        if root not in {"$pod", "$podmeta", "$meta", "$service", "$root"}:
            raise RuleError(f"{where}: unknown path root {root!r}")
        uses.add(root)
    try:
        parse_path(rest)
    except PathSyntaxError as exc:
        raise RuleError(f"{where}: {exc}") from exc


def split_root(expr: str) -> tuple[str | None, str]:
    """Split ``$pod.containers[*]`` into (``$pod``, ``containers[*]``)."""
    if not expr.startswith("$"):
        return None, expr
    match = re.match(r"^(\$[A-Za-z]*)(?:\.(.*)|(\[.*))?$", expr)
    if not match:
        return expr, ""
    return match.group(1), (match.group(2) or match.group(3) or "")


def _normalise_select(raw: Any, where: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise RuleError(f"{where}: 'select' must be a mapping")
    extra = set(raw) - {"kind", "type", "type_matches", "include_deleted"}
    if extra:
        raise RuleError(f"{where}: unknown select key(s) {sorted(extra)}")
    names = raw.get("kind", raw.get("type", []))
    names = [names] if isinstance(names, str) else list(names or [])
    types: list[str] = []
    for name in names:
        if not isinstance(name, str):
            raise RuleError(f"{where}: select kinds must be strings")
        if name.startswith("@"):
            if name not in SELECTOR_GROUPS:
                raise RuleError(f"{where}: unknown selector group {name!r}")
            types.extend(SELECTOR_GROUPS[name])
        else:
            types.append(name)
    matcher = raw.get("type_matches")
    if matcher is not None:
        try:
            re.compile(matcher)
        except (re.error, TypeError) as exc:
            raise RuleError(f"{where}: invalid type_matches regex: {exc}") from exc
    if not types and matcher is None:
        raise RuleError(f"{where}: 'select' needs 'kind'/'type' or 'type_matches'")
    return {
        "types": tuple(dict.fromkeys(types)),
        "type_matches": matcher,
        "include_deleted": bool(raw.get("include_deleted", False)),
    }


def parse_rule(raw: Any, source: str) -> Rule:
    """Validate one raw rule mapping and turn it into a ``Rule``."""
    if not isinstance(raw, dict):
        raise RuleError(f"{source}: each rule must be a mapping")
    rule_id = raw.get("id")
    where = f"{source}: rule {rule_id!r}"
    if not isinstance(rule_id, str) or not _RULE_ID.match(rule_id):
        raise RuleError(f"{where}: 'id' must look like K8S-SEC-001")
    unknown = set(raw) - _RULE_KEYS
    if unknown:
        raise RuleError(f"{where}: unknown key(s) {sorted(unknown)}")
    if raw.get("pillar") not in PILLARS:
        raise RuleError(f"{where}: 'pillar' must be one of {list(PILLARS)}")
    if raw.get("severity") not in SEVERITIES:
        raise RuleError(f"{where}: 'severity' must be one of {list(SEVERITIES)}")
    requires = raw.get("requires")
    if not isinstance(requires, list) or not requires or set(requires) - set(EVIDENCE_KINDS):
        raise RuleError(f"{where}: 'requires' must list evidence kinds from {list(EVIDENCE_KINDS)}")
    refs = raw.get("references")
    if (
        not isinstance(refs, list)
        or not refs
        or not all(isinstance(r, str) and r.startswith("https://") for r in refs)
    ):
        raise RuleError(f"{where}: 'references' must be a non-empty list of https URLs")
    has_check, has_python = "check" in raw, "python" in raw
    if has_check == has_python:
        raise RuleError(f"{where}: define exactly one of 'check' or 'python'")

    uses: set[str] = set()
    select: dict[str, Any] = {}
    for_each: list[str] = []
    if has_check:
        select = _normalise_select(raw.get("select"), where)
        fe = raw.get("for_each", [])
        for_each = [fe] if isinstance(fe, str) else list(fe)
        for expr in for_each:
            if not isinstance(expr, str):
                raise RuleError(f"{where}: 'for_each' entries must be strings")
            _check_path(expr, where, uses)
        for key in ("check", "where", "when"):
            if key in raw:
                _validate_predicate(raw[key], f"{where} ({key})", uses)
        if "where" in raw and not for_each:
            raise RuleError(f"{where}: 'where' only makes sense together with 'for_each'")
    elif not isinstance(raw["python"], str):
        raise RuleError(f"{where}: 'python' must name a built-in check")
    if "$service" in uses and "service" not in requires:
        raise RuleError(f"{where}: paths use $service, so 'requires' must include 'service'")

    return Rule(
        id=rule_id,
        title=_require_str(raw, "title", where),
        pillar=raw["pillar"],
        severity=raw["severity"],
        rationale=_require_str(raw, "rationale", where),
        remediation=_require_str(raw, "remediation", where),
        references=tuple(refs),
        requires=tuple(requires),
        question=_require_str(raw, "question", where),
        select=select,
        for_each=tuple(for_each),
        where=raw.get("where"),
        when=raw.get("when"),
        check=raw.get("check"),
        python=raw.get("python"),
        redact=bool(raw.get("redact", False)),
        source=source,
    )


def _parse_rule_file(text: str, source: str) -> list[Rule]:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RuleError(f"{source}: invalid YAML: {exc}") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("rules"), list):
        raise RuleError(f"{source}: expected a mapping with a top-level 'rules' list")
    return [parse_rule(raw, source) for raw in doc["rules"]]


def load_rules(rules_dir: str | None = None) -> list[Rule]:
    """Load the packaged rules, plus any ``*.yaml`` in ``rules_dir`` (ids must stay unique)."""
    rules: list[Rule] = []
    package_dir = importlib.resources.files("pgctl").joinpath("rules")
    for entry in sorted(package_dir.iterdir(), key=lambda e: e.name):
        if entry.name.endswith(".yaml"):
            rules.extend(
                _parse_rule_file(entry.read_text(encoding="utf-8"), f"builtin:{entry.name}")
            )
    if rules_dir:
        if not os.path.isdir(rules_dir):
            raise RuleError(f"{rules_dir}: rules directory not found")
        for name in sorted(os.listdir(rules_dir)):
            if name.endswith((".yaml", ".yml")):
                path = os.path.join(rules_dir, name)
                try:
                    text = read_bounded(path).decode("utf-8")
                except (OSError, ValueError, UnicodeDecodeError) as exc:
                    raise RuleError(f"{path}: cannot read rule file: {exc}") from exc
                rules.extend(_parse_rule_file(text, path))
    seen: dict[str, str] = {}
    for rule in rules:
        if rule.id in seen:
            raise RuleError(f"duplicate rule id {rule.id} ({seen[rule.id]} and {rule.source})")
        seen[rule.id] = rule.source
    return sorted(rules, key=lambda r: r.id)


# --- Evaluation model -----------------------------------------------------------------


@dataclass
class Context:
    """What a rule can see: every parsed resource plus the (optional) service spec."""

    evidence: EvidenceSet

    @property
    def service(self) -> Resource | None:
        return self.evidence.service

    @property
    def kinds(self) -> set[str]:
        kinds = self.evidence.kinds()
        if self.service is not None:
            kinds.add("service")
        return kinds

    @functools.cached_property
    def pool(self) -> list[Resource]:
        extra = [self.service] if self.service is not None else []
        return [*self.evidence.resources, *extra]


@dataclass
class Witness:
    """A place in the evidence that supports (or contradicts) a verdict."""

    resource: Resource
    path: Path
    note: str


@dataclass
class Verdict:
    state: bool | None  # True / False / None (= unknown)
    witnesses: list[Witness] = field(default_factory=list)


@dataclass
class Outcome:
    """One rule result for one resource, before it is turned into a ``Finding``."""

    resource: str
    status: str
    evidence: list[EvidenceItem] = field(default_factory=list)
    question: str | None = None


@functools.lru_cache(maxsize=512)
def _regex(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.DOTALL)


def _describe(value: Any, redact: bool) -> str:
    if value is MISSING:
        return "is not set"
    if redact:
        return "is set (value hidden)"
    if isinstance(value, dict | list):
        return f"is set ({len(value)} entries)"
    return "= " + truncate(json.dumps(value, default=str), 60)


def apply_op(op: str, expected: Any, value: Any) -> bool:
    """Evaluate a single DSL operator. ``value`` may be ``MISSING``."""
    present = value is not MISSING and value is not None
    if op == "exists":
        return present == bool(expected)
    if op == "absent":
        return (not present) == bool(expected)
    if not present:
        return False
    if op == "equals":
        return strict_equals(value, expected)
    if op in {"gte", "lte", "gt", "lt"}:
        if not (is_number(value) and is_number(expected)):
            return False
        return {
            "gte": value >= expected,
            "lte": value <= expected,
            "gt": value > expected,
            "lt": value < expected,
        }[op]
    if op == "in":
        return any(strict_equals(value, item) for item in expected)
    if op == "matches":
        return (
            isinstance(value, str)
            and len(value) <= MAX_VALUE_CHARS
            and _regex(expected).search(value) is not None
        )
    if op == "contains":
        if isinstance(value, list):
            return any(strict_equals(item, expected) for item in value)
        if isinstance(value, str):
            return isinstance(expected, str) and expected in value
        return isinstance(value, dict) and expected in value
    if op == "has_keys":
        return isinstance(value, dict) and all(key in value for key in expected)
    raise RuleError(f"unknown operator {op!r}")  # unreachable: validated at load time


def _all(states: list[bool | None]) -> bool | None:
    if any(s is False for s in states):
        return False
    return None if any(s is None for s in states) else True


def _any(states: list[bool | None]) -> bool | None:
    if any(s is True for s in states):
        return True
    return None if any(s is None for s in states) else False


def _is_unknown(tree: Any, want: Path) -> bool:
    """True when Terraform's ``after_unknown`` marks ``want`` (or an ancestor) as unknown."""
    node = tree
    for key in want:
        if node is True:
            return True
        node = dig(node, key, default=MISSING)
        if node is MISSING:
            return False
    return node is True


@dataclass
class _Target:
    resource: Resource
    obj: Any
    base: Path
    tokens: tuple[PathToken, ...]


class Evaluator:
    """Evaluates the declarative parts of one rule against the evidence."""

    def __init__(self, rule: Rule, ctx: Context) -> None:
        self.rule = rule
        self.ctx = ctx

    # -- path resolution --
    def _locate(self, expr: str, res: Resource, subject: Path) -> _Target | None:
        root, rest = split_root(expr)
        tokens = parse_path(rest)
        if root is None:
            return _Target(res, dig(res.data, *subject) if subject else res.data, subject, tokens)
        if root == "$root":
            return _Target(res, res.data, (), tokens)
        if root == "$meta":
            return _Target(res, res.meta, ("$meta",), tokens)
        if root == "$service":
            svc = self.ctx.service
            return _Target(svc, svc.data, (), tokens) if svc is not None else None
        table = POD_SPEC_PATHS if root == "$pod" else POD_META_PATHS
        base = table.get(res.type)
        if base is None:
            return _Target(res, MISSING, (), tokens)
        return _Target(res, dig(res.data, *base, default=MISSING), base, tokens)

    def subjects(self, res: Resource) -> list[tuple[Path, str]]:
        out: list[tuple[Path, str]] = []
        for expr in self.rule.for_each:
            target = self._locate(expr, res, ())
            if target is None or target.obj is MISSING:
                continue
            for match in resolve(target.obj, target.tokens, target.base):
                if isinstance(match.value, dict):
                    label = next(
                        (match.value[k] for k in ("name", "alert", "record") if k in match.value),
                        f"item {match.path[-1]}",
                    )
                    out.append((match.path, str(label)))
        return out

    # -- predicates --
    def predicate(self, pred: dict[str, Any], res: Resource, subject: Path, label: str) -> Verdict:
        for name in ("all", "any", "not"):
            if name in pred:
                children = pred[name] if name != "not" else [pred[name]]
                verdicts = [self.predicate(c, res, subject, label) for c in children]
                return self._combine(name, verdicts)
        return self._leaf(pred, res, subject, label)

    @staticmethod
    def _combine(name: str, verdicts: list[Verdict]) -> Verdict:
        states = [v.state for v in verdicts]
        if name == "not":
            inner = verdicts[0]
            return Verdict(None if inner.state is None else not inner.state, inner.witnesses)
        state = _all(states) if name == "all" else _any(states)
        # Keep the witnesses that explain the outcome (the failing/unknown ones, or the first
        # satisfied branch of an ``any``) so evidence stays focused.
        if state is True and name == "any":
            chosen = next(v for v in verdicts if v.state is True).witnesses
        elif state is True:
            chosen = [w for v in verdicts for w in v.witnesses]
        else:
            chosen = [w for v in verdicts if v.state is state for w in v.witnesses]
        return Verdict(state, chosen)

    def _leaf(self, leaf: dict[str, Any], res: Resource, subject: Path, label: str) -> Verdict:
        expr = leaf["path"]
        target = self._locate(expr, res, subject)
        if target is None:  # $service without a service: caught earlier by `requires`
            return Verdict(None, [])
        states: list[bool | None] = []
        witnesses: list[Witness] = []
        for match in resolve(target.obj, target.tokens, target.base):
            value = match.value
            unknown = defaulted = False
            if value is MISSING:
                unknown = target.resource.unknown is not None and _is_unknown(
                    target.resource.unknown, match.want
                )
                if "default" in leaf and not unknown:
                    value, defaulted = leaf["default"], True
            if unknown:
                state: bool | None = None
                text = "is only known after apply"
            else:
                state = all(apply_op(op, leaf[op], value) for op in OPS if op in leaf)
                text = _describe(value, self.rule.redact)
                if defaulted:
                    text = f"is not set (default {text.removeprefix('= ')} assumed)"
            prefix = f"{label}: " if label else ""
            witnesses.append(Witness(target.resource, match.path, f"{prefix}{expr} {text}"))
            states.append(state)
        quantifier = _any if leaf.get("quantifier") == "any" else _all
        state = quantifier(states)
        if state is True and leaf.get("quantifier") == "any":
            witnesses = [w for w, s in zip(witnesses, states, strict=True) if s is True][:1]
        elif state is not True:
            witnesses = [w for w, s in zip(witnesses, states, strict=True) if s is state]
        return Verdict(state, witnesses)

    # -- rule application --
    def applies_to(self, res: Resource) -> bool:
        select = self.rule.select
        if res.type not in select["types"] and not (
            select["type_matches"] and re.search(select["type_matches"], res.type)
        ):
            return False
        deleted = res.kind == "terraform" and res.meta.get("actions") == ["delete"]
        return not deleted or select["include_deleted"]

    def evaluate(self) -> list[Outcome]:
        outcomes = []
        for res in self.ctx.pool:
            if self.applies_to(res):
                outcome = self._on_resource(res)
                if outcome is not None:
                    outcomes.append(outcome)
        return outcomes

    def _on_resource(self, res: Resource) -> Outcome | None:
        rule = self.rule
        if rule.when is not None:
            gate = self.predicate(rule.when, res, (), "")
            if gate.state is False:
                return None
            if gate.state is None:
                return self._unknown_outcome(res, gate.witnesses)
        subjects: list[tuple[Path, str]] = [((), "")]
        if rule.for_each:
            subjects = []
            for path, label in self.subjects(res):
                if rule.where is None or self.predicate(rule.where, res, path, label).state is True:
                    subjects.append((path, label))
            if not subjects:
                return None  # nothing to check on this resource: rule is not applicable
        verdicts = [self.predicate(rule.check or {}, res, p, lbl) for p, lbl in subjects]
        states = [v.state for v in verdicts]
        if any(s is False for s in states):
            status, picked, cap = "fail", [v for v in verdicts if v.state is False], 10
        elif any(s is None for s in states):
            return self._unknown_outcome(
                res, [w for v in verdicts if v.state is None for w in v.witnesses]
            )
        else:
            status, picked, cap = "pass", verdicts, 3
        evidence = _dedupe(witness_evidence(w, rule.redact) for v in picked for w in v.witnesses)
        return Outcome(res.ref, status, evidence[:cap])

    def _unknown_outcome(self, res: Resource, witnesses: list[Witness]) -> Outcome:
        fields = ", ".join(sorted({w.note.split(" is only known")[0] for w in witnesses}))
        question = (
            f"{res.ref}: {fields} is computed at apply time and cannot be read from the plan. "
            "Can you provide post-apply state (`terraform show -json` after apply) or pin the "
            "value in configuration so this rule can be verified?"
        )
        return Outcome(res.ref, "open_question", [], question)


# --- Evidence construction ------------------------------------------------------------


_PLAIN_KEYS = frozenset({"name", "kind", "apiVersion", "namespace", "type"})
_YAML_LINE = re.compile(r"^(\s*(?:-\s+)?)([\w./-]+)\s*:\s*(.*)$")


def mask_excerpt(text: str) -> str:
    """Hide values (not names) on a source line, for rules that touch secrets."""
    if "=" in text:
        return f"{text.split('=', 1)[0]}=<redacted>"
    match = _YAML_LINE.match(text)
    if match:
        lead, key, _ = match.groups()
        return text if key in _PLAIN_KEYS else f"{lead}{key}: <redacted>"
    words = text.split()
    return " ".join([*words[:2], "<redacted>"]) if len(words) > 2 else text


def witness_evidence(w: Witness, redact: bool = False) -> EvidenceItem:
    res = w.resource
    line = res.line_for(w.path)
    text = res.source.line_text(line)
    if text is None or not text.strip():
        key = next((str(p) for p in reversed(w.path) if isinstance(p, str)), res.ref)
        value = dig(res.data, *w.path, default=MISSING)
        shown = "<redacted>" if redact or value is MISSING else json.dumps(value, default=str)
        text = f"{key}: {shown}" if value is not MISSING else res.ref
    elif redact:
        text = mask_excerpt(text.strip())
    return EvidenceItem(res.kind, res.source.path, line, text.strip(), w.note)


def resource_evidence(res: Resource, path: Path, note: str, redact: bool = False) -> EvidenceItem:
    """Evidence pointing at ``path`` inside ``res`` (used by the Python-coded rules)."""
    return witness_evidence(Witness(res, path, note), redact)


def _dedupe(items: Any) -> list[EvidenceItem]:
    seen: set[tuple[str, int | None, str | None]] = set()
    out: list[EvidenceItem] = []
    for item in items:
        key = (item.path, item.line, item.note)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


# --- Python-coded rules (cross-resource) ----------------------------------------------

PythonRule = Callable[[Rule, Context], list[Outcome]]
PYTHON_RULES: dict[str, PythonRule] = {}


def python_rule(name: str) -> Callable[[PythonRule], PythonRule]:
    def register(fn: PythonRule) -> PythonRule:
        PYTHON_RULES[name] = fn
        return fn

    return register


def _ns(res: Resource) -> str:
    return res.namespace or "default"


def _selector_matches(selector: Any, labels: dict[str, Any]) -> bool:
    """Kubernetes label-selector semantics. An empty selector matches everything."""
    if not isinstance(selector, dict):
        return False
    for key, want in (selector.get("matchLabels") or {}).items():
        if labels.get(key) != want:
            return False
    for expr in selector.get("matchExpressions") or []:
        key, op, values = expr.get("key"), expr.get("operator"), expr.get("values") or []
        have = labels.get(key)
        ok = {
            "In": have in values and key in labels,
            "NotIn": have not in values,
            "Exists": key in labels,
            "DoesNotExist": key not in labels,
        }.get(op, False)
        if not ok:
            return False
    return True


def _pod_labels(res: Resource) -> dict[str, Any]:
    labels = dig(res.data, *POD_META_PATHS[res.type], "labels", default={})
    return labels if isinstance(labels, dict) else {}


def _workloads(ctx: Context, *types: str) -> list[Resource]:
    return [r for r in ctx.evidence.of_type(*types) if r.kind == "kubernetes"]


def _hpa_for(ctx: Context, res: Resource) -> Resource | None:
    for hpa in ctx.evidence.of_type("HorizontalPodAutoscaler"):
        ref = dig(hpa.data, "spec", "scaleTargetRef", default={})
        if (
            isinstance(ref, dict)
            and ref.get("kind") == res.type
            and ref.get("name") == res.name
            and _ns(hpa) == _ns(res)
        ):
            return hpa
    return None


def _effective_replicas(ctx: Context, res: Resource) -> tuple[int, EvidenceItem]:
    """Replica count the cluster will actually run: spec.replicas, else the HPA floor, else 1."""
    explicit = dig(res.data, "spec", "replicas")
    if is_number(explicit):
        return int(explicit), resource_evidence(
            res, ("spec", "replicas"), f"spec.replicas = {explicit}"
        )
    hpa = _hpa_for(ctx, res)
    if hpa is not None:
        floor = dig(hpa.data, "spec", "minReplicas", default=1)
        floor = int(floor) if is_number(floor) else 1
        note = f"replicas managed by HPA {hpa.name}; spec.minReplicas = {floor}"
        return floor, resource_evidence(hpa, ("spec", "minReplicas"), note)
    note = "spec.replicas is not set (Kubernetes defaults to 1) and no HPA targets this workload"
    return 1, resource_evidence(res, ("spec",), note)


def _result(res: Resource, ok: bool, *evidence: EvidenceItem) -> Outcome:
    return Outcome(res.ref, "pass" if ok else "fail", list(evidence))


@python_rule("min_replicas")
def _min_replicas(rule: Rule, ctx: Context) -> list[Outcome]:
    out = []
    for res in _workloads(ctx, "Deployment", "StatefulSet"):
        count, item = _effective_replicas(ctx, res)
        out.append(_result(res, count >= 2, item))
    return out


@python_rule("pdb_coverage")
def _pdb_coverage(rule: Rule, ctx: Context) -> list[Outcome]:
    budgets = ctx.evidence.of_type("PodDisruptionBudget")
    out = []
    for res in _workloads(ctx, "Deployment", "StatefulSet"):
        if _effective_replicas(ctx, res)[0] < 2:
            continue  # a single replica cannot be protected by a PDB; K8S-REL-001 covers that
        labels = _pod_labels(res)
        match = next(
            (
                pdb
                for pdb in budgets
                if _ns(pdb) == _ns(res)
                and _selector_matches(dig(pdb.data, "spec", "selector"), labels)
            ),
            None,
        )
        if match is not None:
            note = f"PodDisruptionBudget {match.name} selects this workload's pods"
            out.append(_result(res, True, resource_evidence(match, ("spec", "selector"), note)))
        else:
            note = f"no PodDisruptionBudget in namespace {_ns(res)} selects pod labels {labels}"
            out.append(_result(res, False, resource_evidence(res, ("spec",), note)))
    return out


@python_rule("spread_or_antiaffinity")
def _spread_or_antiaffinity(rule: Rule, ctx: Context) -> list[Outcome]:
    out = []
    for res in _workloads(ctx, "Deployment", "StatefulSet"):
        count, _ = _effective_replicas(ctx, res)
        if count < 2:
            continue
        pod = POD_SPEC_PATHS[res.type]
        spread = dig(res.data, *pod, "topologySpreadConstraints")
        anti = dig(res.data, *pod, "affinity", "podAntiAffinity")
        if spread:
            item = resource_evidence(
                res, (*pod, "topologySpreadConstraints"), "topologySpreadConstraints is set"
            )
        elif anti:
            item = resource_evidence(
                res, (*pod, "affinity", "podAntiAffinity"), "podAntiAffinity is set"
            )
        else:
            note = f"{count} replicas but no topologySpreadConstraints or podAntiAffinity"
            item = resource_evidence(res, pod, note)
        out.append(_result(res, bool(spread or anti), item))
    return out


@python_rule("hpa_coverage")
def _hpa_coverage(rule: Rule, ctx: Context) -> list[Outcome]:
    out = []
    for res in _workloads(ctx, "Deployment", "StatefulSet"):
        hpa = _hpa_for(ctx, res)
        floor = dig(hpa.data, "spec", "minReplicas", default=1) if hpa else 0
        if hpa is not None and is_number(floor) and floor >= 2:
            note = f"HPA {hpa.name} targets this workload (minReplicas {floor})"
            out.append(_result(res, True, resource_evidence(hpa, ("spec", "scaleTargetRef"), note)))
        elif hpa is not None:
            note = f"HPA {hpa.name} has minReplicas {floor}; need >= 2 to keep redundancy"
            out.append(_result(res, False, resource_evidence(hpa, ("spec", "minReplicas"), note)))
        else:
            note = "no HorizontalPodAutoscaler targets this workload"
            out.append(_result(res, False, resource_evidence(res, ("spec",), note)))
    return out


@python_rule("netpol_coverage")
def _netpol_coverage(rule: Rule, ctx: Context) -> list[Outcome]:
    policies = ctx.evidence.of_type("NetworkPolicy")
    out = []
    for res in _workloads(ctx, "Deployment", "StatefulSet", "DaemonSet"):
        labels = _pod_labels(res)
        match = next(
            (
                p
                for p in policies
                if _ns(p) == _ns(res)
                and _selector_matches(dig(p.data, "spec", "podSelector"), labels)
            ),
            None,
        )
        if match is not None:
            note = f"NetworkPolicy {match.name} selects this workload's pods"
            out.append(_result(res, True, resource_evidence(match, ("spec", "podSelector"), note)))
        else:
            note = f"no NetworkPolicy in namespace {_ns(res)} selects pod labels {labels}"
            out.append(_result(res, False, resource_evidence(res, ("spec",), note)))
    return out


def _workload_namespaces(ctx: Context) -> dict[str, list[Resource]]:
    grouped: dict[str, list[Resource]] = {}
    for res in _workloads(ctx, "Deployment", "StatefulSet", "DaemonSet"):
        grouped.setdefault(_ns(res), []).append(res)
    return grouped


@python_rule("default_deny")
def _default_deny(rule: Rule, ctx: Context) -> list[Outcome]:
    out = []
    policies = ctx.evidence.of_type("NetworkPolicy")
    for ns, workloads in sorted(_workload_namespaces(ctx).items()):
        deny = next(
            (
                p
                for p in policies
                if _ns(p) == ns
                and dig(p.data, "spec", "podSelector") == {}
                and "Ingress" in (dig(p.data, "spec", "policyTypes", default=[]) or [])
                and not dig(p.data, "spec", "ingress")
            ),
            None,
        )
        ref = f"Namespace/{ns}"
        if deny is not None:
            note = f"NetworkPolicy {deny.name} denies all ingress by default"
            item = resource_evidence(deny, ("spec", "podSelector"), note)
            out.append(Outcome(ref, "pass", [item]))
        else:
            note = f"namespace {ns} has workloads but no default-deny ingress NetworkPolicy"
            items = [resource_evidence(w, ("kind",), note) for w in workloads[:3]]
            out.append(Outcome(ref, "fail", items))
    return out


@python_rule("resource_quota")
def _resource_quota(rule: Rule, ctx: Context) -> list[Outcome]:
    quotas = ctx.evidence.of_type("ResourceQuota")
    out = []
    for ns, workloads in sorted(_workload_namespaces(ctx).items()):
        quota = next((q for q in quotas if _ns(q) == ns), None)
        ref = f"Namespace/{ns}"
        if quota is not None:
            item = resource_evidence(
                quota, ("spec",), f"ResourceQuota {quota.name} caps namespace {ns}"
            )
            out.append(Outcome(ref, "pass", [item]))
        else:
            note = f"namespace {ns} has workloads but no ResourceQuota"
            items = [resource_evidence(w, ("kind",), note) for w in workloads[:3]]
            out.append(Outcome(ref, "fail", items))
    return out


_DIAGNOSTIC_TARGETS = ("azurerm_storage_account", "azurerm_key_vault")


@python_rule("diagnostic_settings")
def _diagnostic_settings(rule: Rule, ctx: Context) -> list[Outcome]:
    settings = ctx.evidence.of_type("azurerm_monitor_diagnostic_setting")
    out = []
    for res in ctx.evidence.of_type(*_DIAGNOSTIC_TARGETS):
        if res.meta.get("actions") == ["delete"]:
            continue
        address, rid = res.meta.get("address", res.name), res.data.get("id")
        match = None
        for setting in settings:
            refs = setting.meta.get("references", {}).get("target_resource_id", [])
            literal = setting.data.get("target_resource_id")
            if any(r == address or r.startswith(f"{address}.") for r in refs) or (
                rid and literal == rid
            ):
                match = setting
                break
        if match is not None:
            note = f"{match.name} sends diagnostics for this resource"
            item = resource_evidence(match, ("target_resource_id",), note)
            out.append(Outcome(res.ref, "pass", [item]))
        else:
            note = "no azurerm_monitor_diagnostic_setting targets this resource"
            out.append(Outcome(res.ref, "fail", [resource_evidence(res, (), note)]))
    return out


def _points_at(refs: list[str], address: str) -> bool:
    return any(r == address or r.startswith(f"{address}.") for r in refs)


def _container_policies_for(ctx: Context, account: Resource) -> list[Resource]:
    """Container-level immutability policies whose container belongs to ``account``.

    Terraform plans reference resources by address, so the link is policy -> container ->
    account. A literal Azure resource ID that names the account is accepted as a fallback.
    """
    address, name = account.meta.get("address", account.name), account.data.get("name")
    containers = [
        c
        for c in ctx.evidence.of_type("azurerm_storage_container")
        if _points_at(
            c.meta.get("references", {}).get("storage_account_name", [])
            + c.meta.get("references", {}).get("storage_account_id", []),
            address,
        )
    ]
    matched = []
    for policy in ctx.evidence.of_type("azurerm_storage_container_immutability_policy"):
        refs = policy.meta.get("references", {}).get("storage_container_resource_manager_id", [])
        literal = str(policy.data.get("storage_container_resource_manager_id") or "")
        by_ref = any(_points_at(refs, c.meta.get("address", c.name)) for c in containers)
        by_id = bool(name) and f"/storageaccounts/{name}/".lower() in literal.lower()
        if by_ref or by_id:
            matched.append(policy)
    return matched


@python_rule("immutable_storage")
def _immutable_storage(rule: Rule, ctx: Context) -> list[Outcome]:
    svc = ctx.service
    if svc is None or dig(svc.data, "spec", "dataClassification") not in {
        "confidential",
        "restricted",
    }:
        return []
    out = []
    for account in ctx.evidence.of_type("azurerm_storage_account"):
        if account.meta.get("actions") == ["delete"]:
            continue
        states = [
            p.get("state")
            for p in account.data.get("immutability_policy") or []
            if isinstance(p, dict)
        ]
        if any(state in {"Unlocked", "Locked"} for state in states):
            item = resource_evidence(
                account, ("immutability_policy",), "account-level immutability_policy is set"
            )
            out.append(Outcome(account.ref, "pass", [item]))
            continue
        policies = _container_policies_for(ctx, account)
        if policies:
            note = f"container-level immutability policy {policies[0].name} covers this account"
            out.append(Outcome(account.ref, "pass", [resource_evidence(policies[0], (), note)]))
        else:
            note = "no account-level immutability_policy and no container immutability policy"
            out.append(Outcome(account.ref, "fail", [resource_evidence(account, (), note)]))
    return out


@python_rule("error_budget_policy")
def _error_budget_policy(rule: Rule, ctx: Context) -> list[Outcome]:
    svc = ctx.service
    if svc is None:
        return []
    ref = dig(svc.data, "spec", "errorBudgetPolicy")
    if not isinstance(ref, str) or not ref.strip():
        item = resource_evidence(svc, ("spec",), "spec.errorBudgetPolicy is not set")
        return [Outcome(svc.ref, "fail", [item])]
    candidate = os.path.join(ctx.evidence.root, ref)
    if os.path.isabs(ref) or not is_within(candidate, ctx.evidence.root):
        question = (
            f"spec.errorBudgetPolicy is {ref!r}, which is absolute or outside the assessed "
            "tree. Add the policy document under the assessed path so it can be verified."
        )
        return [Outcome(svc.ref, "open_question", [], question)]
    if os.path.isfile(candidate):
        item = resource_evidence(svc, ("spec", "errorBudgetPolicy"), f"policy file {ref} exists")
        return [Outcome(svc.ref, "pass", [item])]
    question = (
        f"spec.errorBudgetPolicy points at {ref!r} but no such file is in the assessed tree. "
        "Is the policy stored elsewhere? If so, include it or assess the repository root."
    )
    return [Outcome(svc.ref, "open_question", [], question)]


_WINDOW_UNITS = "smhdw"
_AND_KEYWORD = re.compile(r"\band\b")
_METRIC_TOKEN = re.compile(r"[A-Za-z_:][A-Za-z0-9_:]*")


def _split_window(token: str) -> tuple[str, str] | None:
    """Split ``slo:error_ratio:rate5m`` into (``slo:error_ratio:rate``, ``5m``).

    Done by hand rather than with a backtracking regex: alert expressions are untrusted and a
    pathological one must not be able to burn CPU (a regex version took seconds on 4 KiB).
    """
    if len(token) < 3 or token[-1] not in _WINDOW_UNITS:
        return None
    cut = len(token) - 1
    while cut > 0 and token[cut - 1].isdigit() and token[cut - 1].isascii():
        cut -= 1
    if cut == len(token) - 1 or cut == 0:
        return None
    family = token[:cut]
    return (family, token[cut:]) if family[-1].isalpha() or family[-1] in "_:" else None


def multiwindow_condition(expr: str) -> tuple[str, str, str] | None:
    """Detect the multiwindow burn-rate shape: two windows of one recording rule joined by ``and``.

    Returns ``(family, window_a, window_b)``, e.g. ``("slo:sli_error:ratio_rate", "1h", "5m")``,
    or ``None``. "Same family" means the metric names are identical apart from the trailing
    window, which is how the SRE Workbook (ch. 5) and generators such as Sloth or Pyrra name
    them. Two raw ``rate(x[5m])`` selectors are deliberately not recognised: without a shared
    recording rule there is no way to tell a damped alert from two unrelated conditions.
    """
    if len(expr) > MAX_VALUE_CHARS:
        return None
    seen: dict[str, list[tuple[int, str]]] = {}
    for match in _METRIC_TOKEN.finditer(expr):
        split = _split_window(match.group())
        if split is not None:
            seen.setdefault(split[0], []).append((match.start(), split[1]))
    if not seen:
        return None
    joins = [m.start() for m in _AND_KEYWORD.finditer(expr)]
    for family, uses in seen.items():
        for join in joins:
            before = {w for pos, w in uses if pos < join}
            after = {w for pos, w in uses if pos > join}
            for first in sorted(before):
                other = sorted(after - {first})
                if other:
                    return family, first, other[0]
    return None


@python_rule("alert_flap_guard")
def _alert_flap_guard(rule: Rule, ctx: Context) -> list[Outcome]:
    out: list[Outcome] = []
    for res in ctx.evidence.of_type("PrometheusRule"):
        passed: list[EvidenceItem] = []
        failed: list[EvidenceItem] = []
        groups = dig(res.data, "groups", default=[])
        for gi, group in enumerate(groups if isinstance(groups, list) else []):
            alerts = dig(group, "rules", default=[]) if isinstance(group, dict) else []
            for ri, alert in enumerate(alerts if isinstance(alerts, list) else []):
                if not isinstance(alert, dict) or "alert" not in alert:
                    continue
                where = ("groups", gi, "rules", ri)
                name = alert["alert"]
                expr = alert.get("expr")
                pair = multiwindow_condition(expr) if isinstance(expr, str) else None
                if alert.get("for") is not None:
                    note = f"{name}: for = {alert['for']}"
                    passed.append(resource_evidence(res, (*where, "for"), note))
                elif pair is not None:
                    note = (
                        f"{name}: no for:, but the condition requires both the {pair[1]} and "
                        f"{pair[2]} windows of {pair[0]}* (multiwindow burn-rate alert)"
                    )
                    passed.append(resource_evidence(res, (*where, "expr"), note))
                else:
                    note = f"{name}: no for: duration and expr is not a two-window condition"
                    failed.append(resource_evidence(res, where, note))
        if failed:
            out.append(Outcome(res.ref, "fail", _dedupe(failed)[:10]))
        elif passed:
            out.append(Outcome(res.ref, "pass", _dedupe(passed)[:3]))
    return out


def evaluate_rule(rule: Rule, ctx: Context) -> list[Outcome]:
    """Run one rule. Missing required evidence yields a single open question, never a pass."""
    missing = [kind for kind in rule.requires if kind not in ctx.kinds]
    if missing:
        label = ", ".join(missing)
        return [Outcome(f"<no {label} evidence>", "open_question", [], rule.question)]
    if rule.python:
        check = PYTHON_RULES.get(rule.python)
        if check is None:
            raise RuleError(f"{rule.id}: unknown python check {rule.python!r}")
        return check(rule, ctx)
    return Evaluator(rule, ctx).evaluate()
