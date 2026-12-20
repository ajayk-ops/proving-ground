"""Core data model: rules, evidence, findings.

The central invariant of the project lives in ``Finding.__post_init__``: a ``pass`` or
``fail`` verdict without at least one evidence item cannot be constructed. "No evidence,
no claim" is therefore enforced by the type, not by convention.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pgctl.util import MAX_EXCERPT_CHARS, Path, truncate

SCHEMA = "pgctl.report/v1"

PILLARS: tuple[str, ...] = (
    "operational_excellence",
    "reliability",
    "security",
    "performance",
    "cost",
)
SEVERITIES: tuple[str, ...] = ("critical", "high", "medium", "low")  # most severe first
SEVERITY_WEIGHT: dict[str, int] = {"critical": 8, "high": 5, "medium": 3, "low": 1}
STATUSES: tuple[str, ...] = ("pass", "fail", "open_question")
EVIDENCE_KINDS: tuple[str, ...] = (
    "kubernetes",
    "terraform",
    "prometheus",
    "github_workflow",
    "dockerfile",
    "service",
)


class PGError(Exception):
    """Base class for errors that should surface as a clean message (exit code 2)."""


class EvidenceError(PGError):
    """An evidence file could not be read or parsed."""


class ServiceSpecError(EvidenceError):
    """service.yaml failed validation; ``problems`` lists every issue found."""

    def __init__(self, path: str, problems: list[str]) -> None:
        self.problems = problems
        super().__init__(f"{path}: invalid service spec:\n  - " + "\n  - ".join(problems))


class RuleError(PGError):
    """A rule definition is malformed."""


class InvariantError(PGError):
    """The no-evidence-no-claim invariant (or a related model invariant) was violated."""


@dataclass(frozen=True)
class EvidenceItem:
    kind: str
    path: str
    line: int | None
    excerpt: str
    note: str | None = None

    def __post_init__(self) -> None:
        if not self.path:
            raise InvariantError("evidence must cite a file path")
        if self.line is not None and self.line < 1:
            raise InvariantError(f"evidence line must be >= 1, got {self.line}")
        object.__setattr__(self, "excerpt", truncate(self.excerpt, MAX_EXCERPT_CHARS))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "path": self.path,
            "line": self.line,
            "excerpt": self.excerpt,
        }
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True)
class Rule:
    """A rule definition. Either declarative (``check``) or backed by a named Python check."""

    id: str
    title: str
    pillar: str
    severity: str
    rationale: str
    remediation: str
    references: tuple[str, ...]
    requires: tuple[str, ...]
    question: str
    select: dict[str, Any] = field(default_factory=dict)
    for_each: tuple[str, ...] = ()
    where: dict[str, Any] | None = None
    when: dict[str, Any] | None = None
    check: dict[str, Any] | None = None
    python: str | None = None
    redact: bool = False
    source: str = "builtin"

    def to_summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "pillar": self.pillar,
            "severity": self.severity,
            "requires": list(self.requires),
            "kind": "python" if self.python else "declarative",
            "references": list(self.references),
        }


@dataclass(frozen=True)
class Finding:
    rule_id: str
    title: str
    pillar: str
    severity: str
    status: str
    resource: str
    evidence: tuple[EvidenceItem, ...]
    rationale: str
    remediation: str
    references: tuple[str, ...]
    question: str | None = None

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise InvariantError(f"{self.rule_id}: unknown status {self.status!r}")
        if self.pillar not in PILLARS:
            raise InvariantError(f"{self.rule_id}: unknown pillar {self.pillar!r}")
        if self.severity not in SEVERITY_WEIGHT:
            raise InvariantError(f"{self.rule_id}: unknown severity {self.severity!r}")
        if self.status in ("pass", "fail") and not self.evidence:
            raise InvariantError(
                f"{self.rule_id}: a {self.status!r} finding for {self.resource!r} has no "
                "evidence; missing evidence must be an open_question"
            )
        if self.status == "open_question" and not (self.question or "").strip():
            raise InvariantError(f"{self.rule_id}: an open_question needs a concrete question")

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule_id": self.rule_id,
            "title": self.title,
            "pillar": self.pillar,
            "severity": self.severity,
            "status": self.status,
            "resource": self.resource,
            "evidence": [item.to_dict() for item in self.evidence],
            "rationale": self.rationale,
            "remediation": self.remediation,
            "references": list(self.references),
        }
        if self.question:
            out["question"] = self.question
        return out


# --- Parsed evidence ----------------------------------------------------------------


class LineMap:
    """Maps a document path (tuple of keys/indexes) to a 1-based source line."""

    def __init__(self, lines: dict[Path, int] | None = None) -> None:
        self._lines: dict[Path, int] = lines if lines is not None else {}

    def set(self, path: Path, line: int) -> None:
        self._lines.setdefault(path, line)

    def get(self, path: Path) -> int | None:
        return self._lines.get(path)

    def nearest(self, path: Path) -> int | None:
        """Line of the deepest recorded ancestor of ``path`` (the path itself included)."""
        for end in range(len(path), -1, -1):
            line = self._lines.get(path[:end])
            if line is not None:
                return line
        return None


@dataclass
class SourceFile:
    """One evidence file as read from disk: identity, hash and text for excerpts."""

    path: str  # relative to the assessed root, POSIX separators
    kind: str
    sha256: str
    lines: tuple[str, ...]
    items: int = 0

    def line_text(self, line: int | None) -> str | None:
        if line is None or not 1 <= line <= len(self.lines):
            return None
        return self.lines[line - 1]


@dataclass
class Resource:
    """A single assessable object (a Deployment, a Terraform resource, a workflow...)."""

    kind: str  # evidence kind
    type: str  # Kubernetes kind / Terraform type / "Workflow" / "Dockerfile" / ...
    name: str
    data: Any
    source: SourceFile
    lines: LineMap
    base: Path = ()  # where ``data`` lives inside the parsed document
    namespace: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    unknown: Any = None  # Terraform ``after_unknown`` mirror of ``data``

    @property
    def ref(self) -> str:
        return f"{self.type}/{self.name}"

    def line_for(self, path: Path) -> int | None:
        return self.lines.nearest(self.base + path)


@dataclass
class EvidenceSet:
    """Everything the engine learned from the target tree."""

    resources: list[Resource] = field(default_factory=list)
    files: list[SourceFile] = field(default_factory=list)
    service: Resource | None = None
    warnings: list[str] = field(default_factory=list)
    root: str = "."

    def kinds(self) -> set[str]:
        return {res.kind for res in self.resources}

    def of_type(self, *types: str) -> list[Resource]:
        wanted = set(types)
        return [res for res in self.resources if res.type in wanted]

    def inventory(self) -> list[dict[str, Any]]:
        return [
            {"kind": f.kind, "path": f.path, "sha256": f.sha256, "items": f.items}
            for f in sorted(self.files, key=lambda f: (f.path, f.kind))
        ]
