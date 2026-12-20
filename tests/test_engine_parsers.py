"""Evidence loaders: line tracking, input limits, hostile-input handling, service validation."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import pytest

from pgctl import util
from pgctl.evidence import (
    load_evidence,
    parse_dockerfile,
    parse_json,
    parse_yaml,
    validate_service,
)
from pgctl.models import EvidenceError, LineMap, ServiceSpecError

GOLD = Path(__file__).parent / "fixtures" / "engine" / "gold"


def test_line_numbers_are_one_based_and_follow_keys_and_list_items() -> None:
    doc = parse_yaml("a:\n  b: 1\n  items:\n    - x: 1\n    - y: 2\n", "t.yaml")[0]
    assert doc.lines.get(("a", "b")) == 2
    assert doc.lines.get(("a", "items", 1)) == 5
    # A missing key falls back to the nearest existing ancestor.
    assert doc.lines.nearest(("a", "items", 1, "nope")) == 5


def test_yaml_on_key_stays_a_string_not_boolean_true() -> None:
    doc = parse_yaml("on:\n  push: {}\njobs: {}\n", "wf.yml")[0]
    assert "on" in doc.data
    assert True not in doc.data


def test_yaml_merge_keys_and_duplicate_key_warning() -> None:
    text = "base: &b {a: 1, b: 2}\nuse:\n  <<: *b\n  b: 3\nuse:\n  c: 1\n"
    doc = parse_yaml(text, "t.yaml")[0]
    assert any("duplicate key 'use'" in w for w in doc.warnings)
    merged = parse_yaml("base: &b {a: 1, b: 2}\nuse:\n  <<: *b\n  b: 3\n", "t.yaml")[0].data["use"]
    assert merged == {"b": 3, "a": 1}


def test_unsafe_yaml_tags_are_never_constructed() -> None:
    text = "x: !!python/object/apply:os.system ['echo pwned']\ny: !Ref Thing\nz: 2020-01-02\n"
    data = parse_yaml(text, "t.yaml")[0].data
    assert data["x"] == ["echo pwned"]  # the tag is ignored: plain data, nothing is executed
    assert data["y"] == "Thing"
    assert data["z"] == "2020-01-02"


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("a: [1, 2\n", "invalid YAML at line"),
        ("a: b: c\n", "invalid YAML at line 1"),
        ("? [complex]\n: 1\n", "complex"),
        ("[" * 5000 + "]" * 5000, "too deep"),
        ("a: " + "[" * 100 + "]" * 100, "nesting deeper"),
    ],
)
def test_malformed_or_hostile_yaml_gives_a_clear_error(text: str, needle: str) -> None:
    with pytest.raises(EvidenceError, match=needle):
        parse_yaml(text, "bad.yaml")


def test_alias_expansion_bomb_is_bounded() -> None:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for i in range(1, 8):
        refs = ", ".join([f"*a{i - 1}"] * 10)
        lines.append(f"a{i}: &a{i} [{refs}]")
    with pytest.raises(EvidenceError, match="expands to over"):
        parse_yaml("\n".join(lines), "bomb.yaml")


def test_too_many_documents_is_rejected() -> None:
    with pytest.raises(EvidenceError, match="YAML documents"):
        parse_yaml("---\na: 1\n" * (util.MAX_DOCS_PER_FILE + 1), "many.yaml")


def test_json_errors_and_depth() -> None:
    with pytest.raises(EvidenceError, match="invalid JSON at line 1"):
        parse_json("{nope", "x.json")
    with pytest.raises(EvidenceError, match="nesting"):
        parse_json("[" * 3000 + "]" * 3000, "deep.json")
    with pytest.raises(EvidenceError, match="nesting deeper"):
        parse_json("[" * 80 + "]" * 80, "deep.json")


def test_json_lines_exist_for_pretty_files_and_not_for_compact_ones() -> None:
    pretty = parse_json(json.dumps({"a": {"b": 1}}, indent=2), "p.json")
    compact = parse_json(json.dumps({"a": {"b": 1}}), "c.json")
    assert pretty.lines.get(("a", "b")) == 3
    assert compact.lines.get(("a", "b")) is None


def test_oversized_discovered_file_is_skipped_with_a_warning(tmp_path: Path) -> None:
    (tmp_path / "big.yaml").write_text("a: " + "x" * (util.MAX_FILE_BYTES + 10))
    evidence = load_evidence(str(tmp_path))
    assert any("big.yaml: skipped, larger than" in w for w in evidence.warnings)
    assert evidence.resources == []


def test_oversized_explicit_file_is_a_hard_error(tmp_path: Path) -> None:
    path = tmp_path / "big.yaml"
    path.write_text("a: " + "x" * (util.MAX_FILE_BYTES + 10))
    with pytest.raises(EvidenceError, match="byte limit"):
        load_evidence(str(path))


def test_read_bounded_rejects_growth_after_stat(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"x" * 10)
    assert util.read_bounded(str(path), 10) == b"x" * 10
    with pytest.raises(ValueError, match="limit"):
        util.read_bounded(str(path), 9)


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
def test_symlink_escaping_the_root_is_skipped(tmp_path: Path) -> None:
    outside = tmp_path / "outside.yaml"
    outside.write_text("apiVersion: v1\nkind: Namespace\nmetadata: {name: leaked}\n")
    root = tmp_path / "root"
    root.mkdir()
    (root / "ok.yaml").write_text("apiVersion: v1\nkind: Namespace\nmetadata: {name: ok}\n")
    os.symlink(outside, root / "link.yaml")
    inside = root / "inside.yaml"
    os.symlink(root / "ok.yaml", inside)
    evidence = load_evidence(str(root))
    names = {r.name for r in evidence.resources}
    assert "leaked" not in names
    assert "ok" in names
    assert any("link.yaml: skipped, symlink points outside" in w for w in evidence.warnings)


def test_directory_symlinks_are_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "x.yaml").write_text("apiVersion: v1\nkind: Namespace\nmetadata: {name: other}\n")
    root = tmp_path / "root"
    root.mkdir()
    os.symlink(outside, root / "dir")
    assert load_evidence(str(root)).resources == []


def test_malformed_file_in_a_directory_becomes_a_warning_not_a_crash(tmp_path: Path) -> None:
    (tmp_path / "bad.yaml").write_text("a: [1, 2\n")
    (tmp_path / "ok.yaml").write_text("apiVersion: v1\nkind: Namespace\nmetadata: {name: ok}\n")
    evidence = load_evidence(str(tmp_path))
    assert [r.name for r in evidence.resources] == ["ok"]
    assert any("bad.yaml: invalid YAML at line" in w for w in evidence.warnings)


def test_missing_target_and_non_utf8(tmp_path: Path) -> None:
    with pytest.raises(EvidenceError, match="no such file"):
        load_evidence(str(tmp_path / "missing"))
    binary = tmp_path / "b.yaml"
    binary.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(EvidenceError, match="UTF-8"):
        load_evidence(str(binary))


def test_inventory_has_sha256_of_each_file(tmp_path: Path) -> None:
    text = "apiVersion: v1\nkind: Namespace\nmetadata: {name: ok}\n"
    # write bytes: write_text() would turn "\n" into "\r\n" on Windows and change the hash
    (tmp_path / "ns.yaml").write_bytes(text.encode())
    (inv,) = load_evidence(str(tmp_path)).inventory()
    assert inv == {
        "kind": "kubernetes",
        "path": "ns.yaml",
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "items": 1,
    }


def test_kubernetes_list_kind_is_expanded() -> None:
    item = "{apiVersion: v1, kind: Namespace, metadata: {name: a}}"
    text = f"apiVersion: v1\nkind: List\nitems:\n  - {item}\n"
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "l.yaml").write_text(text)
        (res,) = load_evidence(tmp).resources
    assert res.ref == "Namespace/a"
    assert res.line_for(("metadata", "name")) == 4


SERVICE = (GOLD / "service.yaml").read_text()


def _service_errors(text: str) -> list[str]:
    doc = parse_yaml(text, "service.yaml")[0]
    return validate_service(doc.data, doc.lines)


def test_valid_service_has_no_problems() -> None:
    assert _service_errors(SERVICE) == []


@pytest.mark.parametrize(
    ("old", "new", "needle"),
    [
        ("provingground.dev/v1", "provingground.dev/v9", "apiVersion"),
        ("kind: Service", "kind: Deployment", "kind: must be 'Service'"),
        ("tier: 1", "tier: 7", "metadata.tier: must be an integer 0"),
        ("tier: 1", "tier: high", "metadata.tier"),
        ("confidential", "top-secret", "dataClassification"),
        ("rpoMinutes: 15", "rpoMinutes: -3", "rpoMinutes"),
        ("objective: 99.9", "objective: 100", "strictly between 0 and 100"),
        ("window: 30d", "window: month", "window"),
        ("critical: true", "critical: maybe", "critical"),
    ],
)
def test_service_validation_reports_clear_errors_with_lines(
    old: str, new: str, needle: str
) -> None:
    problems = _service_errors(SERVICE.replace(old, new, 1))
    assert any(needle in p and p.startswith("line ") for p in problems), problems


def test_service_requires_placeholder_and_name() -> None:
    no_window = SERVICE.replace("{window}", "5m")
    assert any("{window} placeholder" in p for p in _service_errors(no_window))
    nameless = SERVICE.replace("name: shop-api, ", "")
    assert any("metadata.name" in p for p in _service_errors(nameless))
    assert _service_errors("- not a mapping") == ["service.yaml must be a YAML mapping"]


def test_explicit_invalid_service_file_is_a_hard_error(tmp_path: Path) -> None:
    bad = tmp_path / "service.yaml"
    bad.write_text(SERVICE.replace("tier: 1", "tier: 9"))
    with pytest.raises(ServiceSpecError, match="metadata.tier"):
        load_evidence(str(tmp_path), str(bad))
    other = tmp_path / "other.yaml"
    other.write_text("a: 1\n")
    with pytest.raises(EvidenceError, match="not a Proving Ground service spec"):
        load_evidence(str(tmp_path), str(other))
    with pytest.raises(EvidenceError, match="not found"):
        load_evidence(str(tmp_path), str(tmp_path / "nope.yaml"))


def test_second_service_spec_is_ignored_with_a_warning(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(SERVICE)
    (tmp_path / "b.yaml").write_text(SERVICE.replace("shop-api", "other-api"))
    evidence = load_evidence(str(tmp_path))
    assert evidence.service is not None
    assert evidence.service.name == "shop-api"
    assert any("ignoring additional service spec" in w for w in evidence.warnings)


def test_explicit_service_file_overrides_discovery(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(SERVICE)
    chosen = tmp_path / "z.yaml"
    chosen.write_text(SERVICE.replace("shop-api", "chosen-api"))
    evidence = load_evidence(str(tmp_path), str(chosen))
    assert evidence.service is not None
    assert evidence.service.name == "chosen-api"


# --- Dockerfile ----------------------------------------------------------------------


def _docker(text: str) -> dict[str, Any]:
    return parse_dockerfile(text, "Dockerfile")[0]


def test_dockerfile_multistage_args_and_scratch() -> None:
    data = _docker(
        "ARG BASE=python:3.12-slim\nFROM ${BASE} AS build\nFROM build AS test\n"
        "FROM scratch\nCOPY --from=build /a /a\nUSER 1000:1000\n"
    )
    assert [i["ref"] for i in data["images"]] == ["python:3.12-slim"]
    assert data["final"]["user"] == "1000:1000"


def test_dockerfile_continuations_heredocs_and_comments() -> None:
    text = (
        "FROM alpine:3.20\n# a comment\nRUN apk add \\\n    curl \\\n    jq\n"
        "RUN <<EOF\nFROM injected:latest\nEOF\nENV A=1 \\\n  DB_PASSWORD=hunter2\n"
        "HEALTHCHECK NONE\n"
    )
    data, lines, _ = parse_dockerfile(text, "Dockerfile")
    assert [i["ref"] for i in data["images"]] == ["alpine:3.20"]
    assert data["secret_vars"] == [{"name": "DB_PASSWORD", "line": 9}]
    assert data["final"]["healthcheck"] is False
    assert lines.get(("secret_vars", 0)) == 9


def test_dockerfile_remote_add_pipe_to_shell_and_documented_healthcheck() -> None:
    data = _docker(
        "FROM alpine:3.20\n# HEALTHCHECK: kubernetes probes\n"
        "ADD --chown=1:1 https://example.com/x.tgz git@example.com:r.git /opt/\n"
        "ADD local.tgz /opt/\nRUN wget -qO- https://example.com/i | sudo bash\n"
        "ENV TOKEN_FILE=\nARG API_KEY=abc\n"
    )
    assert [a["src"] for a in data["add_urls"]] == [
        "https://example.com/x.tgz",
        "git@example.com:r.git",
    ]
    assert len(data["pipe_to_shell"]) == 1
    assert data["healthcheck_doc"] == "kubernetes probes"
    assert [v["name"] for v in data["secret_vars"]] == ["API_KEY"]


def test_dockerfile_without_from_warns_and_bad_from_errors() -> None:
    assert parse_dockerfile("RUN echo hi\n", "D")[2] == ["D: no FROM instruction found"]
    with pytest.raises(EvidenceError, match="FROM without an image"):
        parse_dockerfile("FROM\n", "D")


def test_line_map_nearest_handles_empty_and_missing() -> None:
    lines = LineMap()
    assert lines.nearest(("a",)) is None
    lines.set((), 4)
    assert lines.nearest(("a", "b")) == 4
