"""Evidence loaders: turn files on disk into line-addressable ``Resource`` objects.

Design notes
------------
* YAML is parsed with ``yaml.compose`` (never ``load``): scalars are built by
  ``SafeConstructor`` so no tag can instantiate arbitrary Python objects, and the node
  tree gives us the source line for every key and list item. Findings can therefore cite
  ``file:line`` instead of just "somewhere in this file".
* Every input is bounded (bytes, documents, depth, total nodes) so a hostile or
  accidental file cannot exhaust memory or CPU through anchors/aliases or deep nesting.
* Files are *data*. Nothing in a parsed document is ever interpreted as an instruction.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shlex
from dataclasses import dataclass, field
from typing import Any

import yaml
from yaml.constructor import SafeConstructor

from pgctl.models import (
    EvidenceError,
    EvidenceSet,
    LineMap,
    Resource,
    ServiceSpecError,
    SourceFile,
)
from pgctl.util import (
    MAX_DEPTH,
    MAX_DOCS_PER_FILE,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_NODES,
    SKIP_DIRS,
    Path,
    is_within,
    posix_relpath,
    read_bounded,
    sha256_bytes,
)

# --- YAML / JSON parsing with line tracking -----------------------------------------


@dataclass
class ParsedDoc:
    data: Any
    lines: LineMap
    warnings: list[str] = field(default_factory=list)


class _Converter:
    """Converts a composed YAML node tree to plain Python while recording source lines."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.nodes = 0
        self.warnings: list[str] = []
        self._constructor = SafeConstructor()

    def convert(self, node: yaml.Node, path: Path, lines: LineMap, depth: int = 0) -> Any:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise EvidenceError(f"{self.name}: document expands to over {MAX_NODES} nodes")
        if depth > MAX_DEPTH:
            raise EvidenceError(f"{self.name}: nesting deeper than {MAX_DEPTH} levels")
        lines.set(path, node.start_mark.line + 1)
        if isinstance(node, yaml.MappingNode):
            return self._mapping(node, path, lines, depth)
        if isinstance(node, yaml.SequenceNode):
            return [
                self.convert(child, (*path, i), lines, depth + 1)
                for i, child in enumerate(node.value)
            ]
        return self._scalar(node)

    def _mapping(self, node: yaml.MappingNode, path: Path, lines: LineMap, depth: int) -> dict:
        out: dict[str, Any] = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                self._merge(out, value_node, path, depth)
                continue
            if not isinstance(key_node, yaml.ScalarNode):
                raise EvidenceError(
                    f"{self.name}: line {key_node.start_mark.line + 1}: "
                    "complex (non-scalar) mapping keys are not supported"
                )
            # Keys are always strings: YAML 1.1 would otherwise turn `on:` into True.
            key = str(key_node.value)
            if key in out:
                self.warnings.append(
                    f"{self.name}:{key_node.start_mark.line + 1}: duplicate key {key!r} "
                    "(the last value wins)"
                )
            lines.set((*path, key), key_node.start_mark.line + 1)
            out[key] = self.convert(value_node, (*path, key), lines, depth + 1)
        return out

    def _merge(self, out: dict, value_node: yaml.Node, path: Path, depth: int) -> None:
        sources = value_node.value if isinstance(value_node, yaml.SequenceNode) else [value_node]
        for source in sources:
            if not isinstance(source, yaml.MappingNode):
                raise EvidenceError(f"{self.name}: '<<' merge needs a mapping")
            # Merged keys have no line of their own; a scratch LineMap keeps the real one clean.
            merged = self._mapping(source, path, LineMap(), depth + 1)
            for key, val in merged.items():
                out.setdefault(key, val)

    def _scalar(self, node: yaml.Node) -> Any:
        try:
            value = self._constructor.construct_object(node, deep=True)
        except yaml.YAMLError:
            # Unknown / unsafe tag (e.g. !!python/object, !Ref): keep the raw text, never construct.
            return str(node.value)
        if isinstance(value, dt.date | dt.datetime):
            return value.isoformat()
        if isinstance(value, bytes | bytearray | set):
            return str(node.value)
        return value


def _yaml_error(name: str, exc: yaml.YAMLError) -> EvidenceError:
    mark = getattr(exc, "problem_mark", None)
    problem = getattr(exc, "problem", None) or str(exc).splitlines()[0]
    where = f" at line {mark.line + 1}" if mark is not None else ""
    return EvidenceError(f"{name}: invalid YAML{where}: {problem}")


def parse_yaml(text: str, name: str) -> list[ParsedDoc]:
    """Parse a (multi-document) YAML file. Raises ``EvidenceError`` with a clear message."""
    docs: list[ParsedDoc] = []
    converter = _Converter(name)
    try:
        for node in yaml.compose_all(text, Loader=yaml.SafeLoader):
            if node is None:
                continue
            if len(docs) >= MAX_DOCS_PER_FILE:
                raise EvidenceError(f"{name}: more than {MAX_DOCS_PER_FILE} YAML documents")
            lines = LineMap()
            docs.append(ParsedDoc(converter.convert(node, (), lines), lines))
    except yaml.YAMLError as exc:
        raise _yaml_error(name, exc) from exc
    except RecursionError as exc:
        raise EvidenceError(f"{name}: nesting too deep to parse safely") from exc
    if docs:
        docs[0].warnings.extend(converter.warnings)
    return docs


def parse_json(text: str, name: str) -> ParsedDoc:
    """Parse JSON; source lines are best-effort (only for pretty-printed, multi-line files)."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise EvidenceError(f"{name}: invalid JSON at line {exc.lineno}: {exc.msg}") from exc
    except RecursionError as exc:
        raise EvidenceError(f"{name}: nesting too deep to parse safely") from exc
    if _depth(data) > MAX_DEPTH:
        raise EvidenceError(f"{name}: nesting deeper than {MAX_DEPTH} levels")
    lines = LineMap()
    if text.count("\n") > 1:
        # JSON is (nearly) a YAML subset; reuse the line-tracking composer. If it disagrees
        # with the JSON parser we simply lose line numbers, never correctness of the data.
        try:
            node = yaml.compose(text, Loader=yaml.SafeLoader)
            if node is not None:
                _Converter(name).convert(node, (), lines)
        except (yaml.YAMLError, EvidenceError, RecursionError):
            lines = LineMap()
    return ParsedDoc(data, lines)


def _depth(value: Any) -> int:
    """Iterative nesting depth (recursion would defeat the point of the limit)."""
    deepest = 0
    visited = 0
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        current, level = stack.pop()
        visited += 1
        deepest = max(deepest, level)
        if visited > MAX_NODES or deepest > MAX_DEPTH:
            return MAX_DEPTH + 1
        children = (
            current.values()
            if isinstance(current, dict)
            else current
            if isinstance(current, list)
            else ()
        )
        stack.extend((c, level + 1) for c in children if isinstance(c, dict | list))
    return deepest


# --- Dockerfile ---------------------------------------------------------------------

_DOCKERFILE_NAME = re.compile(
    r"^(?:Dockerfile|Containerfile)(?:\..+)?$|^.+\.(?:Dockerfile|dockerfile)$"
)
_SECRET_NAME = re.compile(
    r"(?i)(pass(word|wd)?|secret|token|api[_-]?key|private[_-]?key|credential)"
)
_PIPE_TO_SHELL = re.compile(r"(?i)\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b")
_ARG_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?::?-([^}]*))?\}|([A-Za-z_][A-Za-z0-9_]*))")
_HEALTH_DOC = re.compile(r"^\s*#\s*HEALTHCHECK\s*:\s*(\S.*)$", re.IGNORECASE)
_HEREDOC = re.compile(r"<<-?\s*[\"']?([A-Za-z_][A-Za-z0-9_]*)[\"']?")
_URL_SOURCE = re.compile(r"(?i)^(https?://|git@|git://)")


def is_dockerfile_name(filename: str) -> bool:
    return bool(_DOCKERFILE_NAME.match(filename))


def _logical_instructions(text: str) -> tuple[list[tuple[int, str, str]], list[tuple[int, str]]]:
    """Split a Dockerfile into (line, INSTRUCTION, args) plus the comment lines."""
    out: list[tuple[int, str, str]] = []
    comments: list[tuple[int, str]] = []
    buffer: list[str] = []
    start = 0
    heredoc_end: str | None = None

    def flush() -> None:
        nonlocal buffer, heredoc_end
        logical = " ".join(buffer).strip()
        buffer = []
        if not logical:
            return
        cmd, _, args = logical.partition(" ")
        out.append((start, cmd.upper(), args.strip()))
        heredoc = _HEREDOC.search(args) if cmd.upper() in {"RUN", "COPY", "ADD"} else None
        if heredoc:
            heredoc_end = heredoc.group(1)

    for number, raw in enumerate(text.splitlines(), start=1):
        if heredoc_end is not None:
            if raw.strip() == heredoc_end:
                heredoc_end = None
            continue
        stripped = raw.strip()
        if stripped.startswith("#"):
            comments.append((number, raw))
            continue
        if not stripped and not buffer:
            continue
        if not buffer:
            start = number
        continued = stripped.endswith("\\")
        buffer.append(stripped[:-1].rstrip() if continued else stripped)
        if not continued:
            flush()
    flush()
    return out, comments


def _substitute(value: str, args: dict[str, str]) -> str:
    def repl(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(3)
        default = match.group(2)
        if name in args:
            return args[name]
        return default if default is not None else match.group(0)

    return _ARG_REF.sub(repl, value)


def _env_pairs(args: str) -> list[tuple[str, str]]:
    """Parse ENV/ARG arguments (both ``K=V K2=V2`` and legacy ``K V`` forms)."""
    try:
        tokens = shlex.split(args, posix=True)
    except ValueError:
        tokens = args.split()
    if tokens and "=" not in tokens[0]:
        return [(tokens[0], " ".join(tokens[1:]))]
    pairs = []
    for token in tokens:
        key, sep, value = token.partition("=")
        pairs.append((key, value if sep else ""))
    return pairs


def parse_dockerfile(text: str, name: str) -> tuple[dict[str, Any], LineMap, list[str]]:
    """Reduce a Dockerfile to the facts the rules need, with a source line for each fact."""
    instructions, comments = _logical_instructions(text)
    lines = LineMap()
    build_args: dict[str, str] = {}
    stage_names: set[str] = set()
    images: list[dict[str, Any]] = []
    add_urls: list[dict[str, Any]] = []
    secret_vars: list[dict[str, Any]] = []
    pipes: list[dict[str, Any]] = []
    final: dict[str, Any] = {"healthcheck": False}
    seen_from = False
    first_line = instructions[0][0] if instructions else 1

    for number, cmd, args in instructions:
        if cmd == "ARG" and not seen_from:
            build_args.update(_env_pairs(args))
        if cmd == "FROM":
            seen_from = True
            final = {"healthcheck": False}
            lines.set(("final",), number)
            tokens = [t for t in args.split() if not t.startswith("--")]
            if not tokens:
                raise EvidenceError(f"{name}: line {number}: FROM without an image")
            ref = _substitute(tokens[0], build_args)
            if ref.lower() != "scratch" and ref.lower() not in stage_names:
                lines.set(("images", len(images)), number)
                images.append({"ref": ref, "line": number})
            if len(tokens) >= 3 and tokens[1].upper() == "AS":
                stage_names.add(tokens[2].lower())
        elif cmd == "USER" and seen_from and args.split():
            final["user"] = _substitute(args.split()[0], build_args)
            lines.set(("final", "user"), number)
        elif cmd == "HEALTHCHECK" and seen_from:
            final["healthcheck"] = not args.upper().startswith("NONE")
            lines.set(("final", "healthcheck"), number)
        elif cmd == "ADD":
            for src in [t for t in args.split() if not t.startswith("--")][:-1]:
                if _URL_SOURCE.match(src):
                    lines.set(("add_urls", len(add_urls)), number)
                    add_urls.append({"src": src, "line": number})
        elif cmd == "RUN" and _PIPE_TO_SHELL.search(args):
            lines.set(("pipe_to_shell", len(pipes)), number)
            pipes.append({"line": number})
        if cmd in {"ENV", "ARG"}:
            for key, value in _env_pairs(args):
                if _SECRET_NAME.search(key) and value:
                    lines.set(("secret_vars", len(secret_vars)), number)
                    secret_vars.append({"name": key, "line": number})

    data: dict[str, Any] = {
        "images": images,
        "final": final,
        "add_urls": add_urls,
        "secret_vars": secret_vars,
        "pipe_to_shell": pipes,
    }
    for number, raw in comments:
        match = _HEALTH_DOC.match(raw)
        if match:
            data["healthcheck_doc"] = match.group(1).strip()
            lines.set(("healthcheck_doc",), number)
            break
    lines.set((), first_line)
    return data, lines, ([] if seen_from else [f"{name}: no FROM instruction found"])


# --- service.yaml validation ----------------------------------------------------------

DATA_CLASSES = ("public", "internal", "confidential", "restricted")
SERVICE_API_VERSION = "provingground.dev/v1"
_WINDOW = re.compile(r"^[1-9][0-9]*[smhdw]$")


def _is_num(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def validate_service(data: Any, lines: LineMap) -> list[str]:
    """Return every problem found in a service.yaml document (empty list means valid)."""
    problems: list[str] = []

    def bad(path: Path, message: str) -> None:
        line = lines.nearest(path)
        shown = ".".join(str(p) for p in path) or "<root>"
        problems.append(f"line {line or '?'}: {shown}: {message}")

    if not isinstance(data, dict):
        return ["service.yaml must be a YAML mapping"]
    if data.get("apiVersion") != SERVICE_API_VERSION:
        bad(("apiVersion",), f"must be {SERVICE_API_VERSION!r}, got {data.get('apiVersion')!r}")
    if data.get("kind") != "Service":
        bad(("kind",), f"must be 'Service', got {data.get('kind')!r}")

    meta = data.get("metadata")
    if not isinstance(meta, dict):
        bad(("metadata",), "must be a mapping with at least 'name'")
        meta = {}
    if not (isinstance(meta.get("name"), str) and meta["name"].strip()):
        bad(("metadata", "name"), "is required and must be a non-empty string")
    if "owner" in meta and not (isinstance(meta["owner"], str) and meta["owner"].strip()):
        bad(("metadata", "owner"), "must be a non-empty string")
    tier = meta.get("tier")
    if "tier" in meta and not (
        isinstance(tier, int) and not isinstance(tier, bool) and 0 <= tier <= 3
    ):
        bad(
            ("metadata", "tier"),
            f"must be an integer 0 (critical) to 3 (best effort), got {tier!r}",
        )

    spec = data.get("spec", {})
    if not isinstance(spec, dict):
        bad(("spec",), "must be a mapping")
        return problems
    _validate_spec(spec, bad)
    return problems


def _validate_spec(spec: dict[str, Any], bad: Any) -> None:
    if "dataClassification" in spec and spec["dataClassification"] not in DATA_CLASSES:
        bad(
            ("spec", "dataClassification"),
            f"must be one of {list(DATA_CLASSES)}, got {spec['dataClassification']!r}",
        )
    if "recovery" in spec:
        recovery = spec["recovery"]
        if not isinstance(recovery, dict):
            bad(("spec", "recovery"), "must be a mapping with rpoMinutes / rtoMinutes")
        else:
            for key in ("rpoMinutes", "rtoMinutes"):
                if key in recovery and not (_is_num(recovery[key]) and recovery[key] >= 0):
                    bad(("spec", "recovery", key), f"must be a number >= 0, got {recovery[key]!r}")
    if "dependencies" in spec:
        deps = spec["dependencies"]
        if not isinstance(deps, list):
            bad(("spec", "dependencies"), "must be a list")
        else:
            for i, dep in enumerate(deps):
                base = ("spec", "dependencies", i)
                if not isinstance(dep, dict) or not isinstance(dep.get("name"), str):
                    bad(base, "each dependency needs a string 'name'")
                elif "critical" in dep and not isinstance(dep["critical"], bool):
                    bad((*base, "critical"), f"must be true or false, got {dep['critical']!r}")
    if "errorBudgetPolicy" in spec and not (
        isinstance(spec["errorBudgetPolicy"], str) and spec["errorBudgetPolicy"].strip()
    ):
        bad(("spec", "errorBudgetPolicy"), "must be a non-empty path string")
    if "slos" in spec:
        slos = spec["slos"]
        if not isinstance(slos, list):
            bad(("spec", "slos"), "must be a list")
        else:
            for i, slo in enumerate(slos):
                _validate_slo(slo, ("spec", "slos", i), bad)


def _validate_slo(slo: Any, base: Path, bad: Any) -> None:
    if not isinstance(slo, dict):
        bad(base, "each SLO must be a mapping")
        return
    if not (isinstance(slo.get("name"), str) and slo["name"].strip()):
        bad((*base, "name"), "is required and must be a non-empty string")
    objective = slo.get("objective")
    if not (_is_num(objective) and 0 < objective < 100):
        bad(
            (*base, "objective"),
            f"must be a percentage strictly between 0 and 100, got {objective!r}",
        )
    window = slo.get("window")
    if not (isinstance(window, str) and _WINDOW.match(window)):
        bad(
            (*base, "window"),
            f"must look like '30d' (a number plus s, m, h, d or w), got {window!r}",
        )
    sli = slo.get("sli")
    expr = sli.get("errorRatio") if isinstance(sli, dict) else None
    if not isinstance(expr, str) or "{window}" not in expr:
        bad((*base, "sli", "errorRatio"), "is required and must contain the {window} placeholder")
    if "runbook" in slo and not (isinstance(slo["runbook"], str) and slo["runbook"].strip()):
        bad((*base, "runbook"), "must be a non-empty path or URL string")


# --- Building resources from parsed documents -----------------------------------------

_WORKFLOW_DIR = "/.github/workflows/"


def _k8s_name(doc: dict[str, Any]) -> str:
    meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
    return str(meta.get("name") or meta.get("generateName") or "unnamed")


def _k8s_namespace(doc: dict[str, Any]) -> str | None:
    meta = doc.get("metadata")
    ns = meta.get("namespace") if isinstance(meta, dict) else None
    return str(ns) if ns else None


def _triggers(on: Any) -> list[str]:
    if isinstance(on, str):
        return [on]
    if isinstance(on, list | dict):
        return [str(t) for t in on]
    return []


def classify_yaml_doc(doc: Any, rel_path: str) -> str | None:
    """Decide which evidence kind a parsed YAML document is, or ``None`` if irrelevant."""
    if not isinstance(doc, dict):
        return None
    api_version, kind = doc.get("apiVersion"), doc.get("kind")
    if isinstance(api_version, str) and isinstance(kind, str):
        if api_version.startswith("provingground.dev/") and kind == "Service":
            return "service"
        return "prometheus" if kind == "PrometheusRule" else "kubernetes"
    groups = doc.get("groups")
    if (
        isinstance(groups, list)
        and groups
        and all(isinstance(g, dict) and "rules" in g for g in groups)
    ):
        return "prometheus"
    in_workflow_dir = _WORKFLOW_DIR in f"/{rel_path}".lower()
    if isinstance(doc.get("jobs"), dict) and (in_workflow_dir or "on" in doc):
        return "github_workflow"
    return None


def _build_k8s(
    doc: dict[str, Any], base: Path, source: SourceFile, lines: LineMap
) -> list[Resource]:
    if doc["kind"] == "List" and isinstance(doc.get("items"), list):
        out: list[Resource] = []
        for i, item in enumerate(doc["items"]):
            if isinstance(item, dict) and isinstance(item.get("kind"), str):
                out.extend(_build_k8s(item, (*base, "items", i), source, lines))
        return out
    return [
        Resource(
            kind="kubernetes",
            type=doc["kind"],
            name=_k8s_name(doc),
            data=doc,
            source=source,
            lines=lines,
            base=base,
            namespace=_k8s_namespace(doc),
        )
    ]


def _build_prometheus(doc: dict[str, Any], source: SourceFile, lines: LineMap) -> Resource:
    if doc.get("kind") == "PrometheusRule":
        spec = doc.get("spec") if isinstance(doc.get("spec"), dict) else {}
        return Resource(
            "prometheus", "PrometheusRule", _k8s_name(doc), spec, source, lines, ("spec",)
        )
    stem = os.path.splitext(os.path.basename(source.path))[0]
    return Resource("prometheus", "PrometheusRule", stem, doc, source, lines)


def _build_workflow(doc: dict[str, Any], source: SourceFile, lines: LineMap) -> Resource:
    name = str(doc.get("name") or os.path.basename(source.path))
    meta = {"triggers": _triggers(doc.get("on"))}
    return Resource("github_workflow", "Workflow", name, doc, source, lines, meta=meta)


def _config_references(doc: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    """Map address -> {attribute: [references]} from ``configuration`` (module calls included)."""
    out: dict[str, dict[str, list[str]]] = {}

    def walk(module: Any, prefix: str, depth: int) -> None:
        if not isinstance(module, dict) or depth > 8:
            return
        for res in module.get("resources") or []:
            if not isinstance(res, dict) or not isinstance(res.get("address"), str):
                continue
            exprs = res.get("expressions") if isinstance(res.get("expressions"), dict) else {}
            out[prefix + res["address"]] = {
                attr: [str(r) for r in val["references"]]
                for attr, val in exprs.items()
                if isinstance(val, dict) and isinstance(val.get("references"), list)
            }
        for call_name, call in (module.get("module_calls") or {}).items():
            if isinstance(call, dict):
                walk(call.get("module"), f"{prefix}module.{call_name}.", depth + 1)

    config = doc.get("configuration")
    if isinstance(config, dict):
        walk(config.get("root_module"), "", 0)
    return out


def _build_terraform(doc: dict[str, Any], source: SourceFile, lines: LineMap) -> list[Resource]:
    """Resources from ``resource_changes`` (a plan) or, failing that, ``planned_values``."""
    refs = _config_references(doc)
    out: list[Resource] = []
    changes = doc.get("resource_changes")
    if isinstance(changes, list):
        for i, rc in enumerate(changes):
            if not isinstance(rc, dict) or rc.get("mode", "managed") != "managed":
                continue
            change = rc.get("change") if isinstance(rc.get("change"), dict) else {}
            after = change.get("after")
            address = str(rc.get("address") or f"{rc.get('type')}.{rc.get('name')}")
            meta = {
                "address": address,
                "actions": [str(a) for a in change.get("actions") or []],
                "references": refs.get(address, {}),
            }
            out.append(
                Resource(
                    "terraform",
                    str(rc.get("type", "unknown")),
                    address,
                    after if isinstance(after, dict) else {},
                    source,
                    lines,
                    ("resource_changes", i, "change", "after"),
                    meta=meta,
                    unknown=change.get("after_unknown"),
                )
            )
        return out
    planned = doc.get("planned_values")
    if isinstance(planned, dict):
        _planned_values(
            planned.get("root_module"), ("planned_values", "root_module"), refs, source, lines, out
        )
    return out


def _planned_values(
    module: Any,
    base: Path,
    refs: dict[str, dict[str, list[str]]],
    source: SourceFile,
    lines: LineMap,
    out: list[Resource],
    depth: int = 0,
) -> None:
    if not isinstance(module, dict) or depth > 8:
        return
    for i, res in enumerate(module.get("resources") or []):
        if not isinstance(res, dict) or res.get("mode", "managed") != "managed":
            continue
        values = res.get("values") if isinstance(res.get("values"), dict) else {}
        address = str(res.get("address") or f"{res.get('type')}.{res.get('name')}")
        meta = {"address": address, "actions": ["create"], "references": refs.get(address, {})}
        out.append(
            Resource(
                "terraform",
                str(res.get("type", "unknown")),
                address,
                values,
                source,
                lines,
                (*base, "resources", i, "values"),
                meta=meta,
            )
        )
    for i, child in enumerate(module.get("child_modules") or []):
        _planned_values(child, (*base, "child_modules", i), refs, source, lines, out, depth + 1)


def _build_service(parsed: ParsedDoc, source: SourceFile) -> Resource:
    problems = validate_service(parsed.data, parsed.lines)
    if problems:
        raise ServiceSpecError(source.path, problems)
    name = str(parsed.data["metadata"]["name"])
    # "ServiceSpec", not "Service": a Kubernetes Service object has type "Service".
    return Resource("service", "ServiceSpec", name, parsed.data, source, parsed.lines)


# --- Discovery ------------------------------------------------------------------------


def _read_text(abs_path: str) -> tuple[bytes, str]:
    try:
        raw = read_bounded(abs_path)
    except ValueError as exc:
        raise EvidenceError(f"{abs_path}: {exc}") from exc
    except OSError as exc:
        raise EvidenceError(f"{abs_path}: cannot read: {exc.strerror or exc}") from exc
    try:
        return raw, raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EvidenceError(f"{abs_path}: not valid UTF-8 text") from exc


def load_file(
    abs_path: str, root: str, evidence: EvidenceSet, *, explicit_service: bool = False
) -> None:
    """Parse one file and add whatever evidence it contains to ``evidence``.

    Raises ``EvidenceError`` (or ``ServiceSpecError``) with a user-readable message.
    """
    rel = posix_relpath(abs_path, root)
    filename = os.path.basename(abs_path)
    suffix = os.path.splitext(filename)[1].lower()
    raw, text = _read_text(abs_path)
    digest = sha256_bytes(raw)
    text_lines = tuple(text.splitlines())

    def register(resources: list[Resource]) -> None:
        if not resources:
            return
        source = resources[0].source
        source.items = len(resources)
        evidence.files.append(source)
        for res in resources:
            if res.kind == "service":
                _adopt_service(evidence, res, explicit_service)
            else:
                evidence.resources.append(res)

    if is_dockerfile_name(filename):
        data, lines, warns = parse_dockerfile(text, rel)
        evidence.warnings.extend(warns)
        source = SourceFile(rel, "dockerfile", digest, text_lines)
        register([Resource("dockerfile", "Dockerfile", rel, data, source, lines)])
        return
    if suffix == ".json":
        parsed_json = parse_json(text, rel)
        doc = parsed_json.data
        if (
            isinstance(doc, dict)
            and "format_version" in doc
            and ("resource_changes" in doc or "planned_values" in doc)
        ):
            source = SourceFile(rel, "terraform", digest, text_lines)
            register(_build_terraform(doc, source, parsed_json.lines))
        return
    if suffix not in {".yaml", ".yml"}:
        return
    buckets: dict[str, list[Resource]] = {}
    sources: dict[str, SourceFile] = {}
    for parsed in parse_yaml(text, rel):
        evidence.warnings.extend(parsed.warnings)
        kind = classify_yaml_doc(parsed.data, rel)
        if kind is None:
            continue
        source = sources.setdefault(kind, SourceFile(rel, kind, digest, text_lines))
        if kind == "kubernetes":
            made = _build_k8s(parsed.data, (), source, parsed.lines)
        elif kind == "prometheus":
            made = [_build_prometheus(parsed.data, source, parsed.lines)]
        elif kind == "github_workflow":
            made = [_build_workflow(parsed.data, source, parsed.lines)]
        else:
            made = [_build_service(parsed, source)]
        buckets.setdefault(kind, []).extend(made)
    for resources in buckets.values():
        register(resources)


def _adopt_service(evidence: EvidenceSet, res: Resource, explicit: bool) -> None:
    if evidence.service is None or explicit:
        evidence.service = res
    else:
        evidence.warnings.append(
            f"{res.source.path}: ignoring additional service spec "
            f"(using {evidence.service.source.path})"
        )


def load_evidence(target: str, service_file: str | None = None) -> EvidenceSet:
    """Discover and parse evidence under ``target`` (a directory or a single file).

    An unparseable *discovered* file becomes a warning so one broken file does not hide the
    rest; an explicitly named ``service_file`` that is invalid is a hard error.
    """
    if not os.path.exists(target):
        raise EvidenceError(f"{target}: no such file or directory")
    is_dir = os.path.isdir(target)
    root = target if is_dir else (os.path.dirname(os.path.abspath(target)) or ".")
    evidence = EvidenceSet(root=root)

    if service_file:
        if not os.path.isfile(service_file):
            raise EvidenceError(f"{service_file}: service file not found")
        load_file(service_file, root, evidence, explicit_service=True)
        if evidence.service is None:
            raise EvidenceError(f"{service_file}: is not a Proving Ground service spec")

    for abs_path in _candidates(target, root, is_dir, evidence):
        if service_file and os.path.samefile(abs_path, service_file):
            continue
        if not is_dir:
            load_file(abs_path, root, evidence)  # a file the user named must parse
            continue
        try:
            load_file(abs_path, root, evidence)
        except EvidenceError as exc:  # includes ServiceSpecError
            evidence.warnings.append(str(exc))
    _dedupe_files(evidence)
    return evidence


def _candidates(target: str, root: str, is_dir: bool, evidence: EvidenceSet) -> list[str]:
    if not is_dir:
        return [target]
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for filename in sorted(filenames):
            abs_path = os.path.join(dirpath, filename)
            suffix = os.path.splitext(filename)[1].lower()
            if suffix not in {".yaml", ".yml", ".json"} and not is_dockerfile_name(filename):
                continue
            rel = posix_relpath(abs_path, root)
            if os.path.islink(abs_path) and not is_within(abs_path, root):
                evidence.warnings.append(f"{rel}: skipped, symlink points outside the target")
                continue
            if not os.path.isfile(abs_path):
                continue
            if os.path.getsize(abs_path) > MAX_FILE_BYTES:
                evidence.warnings.append(f"{rel}: skipped, larger than {MAX_FILE_BYTES} bytes")
                continue
            if len(found) >= MAX_FILES:
                evidence.warnings.append(f"stopped after {MAX_FILES} files")
                return found
            found.append(abs_path)
    return found


def _dedupe_files(evidence: EvidenceSet) -> None:
    seen: set[tuple[str, str]] = set()
    unique = []
    for src in evidence.files:
        key = (src.path, src.kind)
        if key not in seen:
            seen.add(key)
            unique.append(src)
    evidence.files = unique
