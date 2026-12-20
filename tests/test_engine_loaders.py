"""Classification and normalisation of each evidence kind (Terraform shapes, CRDs, workflows)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pgctl.evidence import classify_yaml_doc, load_evidence
from pgctl.models import EvidenceSet


def _write(root: Path, name: str, text: str) -> None:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def _load(root: Path) -> EvidenceSet:
    return load_evidence(str(root))


def test_prometheus_rule_crd_is_normalised_to_its_spec_with_correct_lines(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "rules.yaml",
        "apiVersion: monitoring.coreos.com/v1\nkind: PrometheusRule\nmetadata: {name: slo}\n"
        "spec:\n  groups:\n    - name: g\n      rules:\n"
        "        - alert: A\n          expr: up == 0\n",
    )
    (res,) = _load(tmp_path).resources
    assert (res.kind, res.type, res.name) == ("prometheus", "PrometheusRule", "slo")
    assert res.data["groups"][0]["rules"][0]["alert"] == "A"
    assert res.line_for(("groups", 0, "rules", 0, "alert")) == 8


def test_plain_rule_file_workflow_and_service_are_classified_by_content(tmp_path: Path) -> None:
    assert classify_yaml_doc({"groups": [{"name": "g", "rules": []}]}, "x.yaml") == "prometheus"
    assert classify_yaml_doc({"jobs": {"a": {}}, "on": "push"}, "ci.yml") == "github_workflow"
    assert classify_yaml_doc({"jobs": {"a": {}}}, ".github/workflows/x.yml") == "github_workflow"
    assert classify_yaml_doc({"jobs": {"a": {}}}, "x.yml") is None  # not obviously a workflow
    assert classify_yaml_doc({"services": {}}, "docker-compose.yml") is None
    assert classify_yaml_doc(["a"], "x.yaml") is None
    assert classify_yaml_doc({"apiVersion": "v1", "kind": "Service"}, "s.yaml") == "kubernetes"


def test_workflow_triggers_are_normalised_from_every_syntax(tmp_path: Path) -> None:
    for i, on in enumerate(["push", "[push, pull_request]", "{pull_request_target: {}}"]):
        _write(tmp_path, f"w{i}.yml", f"on: {on}\njobs:\n  a:\n    runs-on: x\n")
    triggers = {r.name: r.meta["triggers"] for r in _load(tmp_path).resources}
    assert sorted(map(tuple, triggers.values())) == [
        ("pull_request_target",),
        ("push",),
        ("push", "pull_request"),
    ]


def test_one_file_can_hold_several_evidence_kinds(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "mixed.yaml",
        "apiVersion: v1\nkind: Namespace\nmetadata: {name: a}\n---\n"
        "groups:\n  - name: g\n    rules: []\n---\nnot: relevant\n",
    )
    evidence = _load(tmp_path)
    assert {f.kind for f in evidence.files} == {"kubernetes", "prometheus"}
    assert {r.kind for r in evidence.resources} == {"kubernetes", "prometheus"}


def _plan_resource(rtype: str, name: str, values: dict[str, Any], mode: str = "managed") -> dict:
    return {
        "address": f"{rtype}.{name}",
        "mode": mode,
        "type": rtype,
        "name": name,
        "values": values,
    }


def test_planned_values_with_child_modules_are_read_when_there_are_no_resource_changes(
    tmp_path: Path,
) -> None:
    plan = {
        "format_version": "1.2",
        "planned_values": {
            "root_module": {
                "resources": [
                    _plan_resource("azurerm_key_vault", "main", {"purge_protection_enabled": True}),
                    _plan_resource("azurerm_client_config", "current", {}, mode="data"),
                ],
                "child_modules": [
                    {"resources": [_plan_resource("azurerm_storage_account", "x", {"name": "s"})]}
                ],
            }
        },
    }
    _write(tmp_path, "plan.json", json.dumps(plan, indent=2))
    resources = {r.type: r for r in _load(tmp_path).resources}
    assert set(resources) == {"azurerm_key_vault", "azurerm_storage_account"}
    assert resources["azurerm_key_vault"].data == {"purge_protection_enabled": True}
    assert resources["azurerm_key_vault"].line_for(("purge_protection_enabled",)) > 1


def test_resource_changes_skip_data_sources_and_record_actions_and_references(
    tmp_path: Path,
) -> None:
    plan = {
        "format_version": "1.2",
        "resource_changes": [
            {
                "address": "data.x.y",
                "mode": "data",
                "type": "x",
                "name": "y",
                "change": {"actions": ["read"], "after": {}},
            },
            {
                "address": "module.m.azurerm_key_vault.kv",
                "mode": "managed",
                "type": "azurerm_key_vault",
                "name": "kv",
                "change": {"actions": ["delete"], "after": None, "after_unknown": {}},
            },
        ],
        "configuration": {
            "root_module": {
                "module_calls": {
                    "m": {
                        "module": {
                            "resources": [
                                {
                                    "address": "azurerm_key_vault.kv",
                                    "expressions": {"name": {"references": ["var.name"]}},
                                }
                            ]
                        }
                    }
                }
            }
        },
    }
    _write(tmp_path, "plan.json", json.dumps(plan))
    (res,) = _load(tmp_path).resources
    assert res.data == {}  # a deleted resource has no "after"
    assert res.meta["actions"] == ["delete"]
    assert res.meta["references"] == {"name": ["var.name"]}
    assert res.line_for(("name",)) is None  # compact JSON: lines are unknowable, not guessed


def test_unrelated_json_and_unknown_text_files_are_ignored(tmp_path: Path) -> None:
    _write(tmp_path, "package.json", '{"name": "x", "version": "1"}')
    _write(tmp_path, "notes.txt", "apiVersion: v1\nkind: Namespace\n")
    evidence = _load(tmp_path)
    assert evidence.resources == []
    assert evidence.files == []
    assert evidence.warnings == []


def test_skipped_directories_are_not_scanned(tmp_path: Path) -> None:
    ns = "apiVersion: v1\nkind: Namespace\nmetadata: {name: n}\n"
    _write(tmp_path, "node_modules/x/ns.yaml", ns)
    _write(tmp_path, ".terraform/ns.yaml", ns)
    _write(tmp_path, "real/ns.yaml", ns)
    assert [r.source.path for r in _load(tmp_path).resources] == ["real/ns.yaml"]


def test_dockerfile_name_variants_are_recognised(tmp_path: Path) -> None:
    for name in ("Dockerfile", "Dockerfile.prod", "api.Dockerfile", "Containerfile"):
        _write(tmp_path, name, "FROM alpine:3.20\nUSER 1000\n")
    _write(
        tmp_path, "Dockerfile.md", "FROM alpine:3.20\n"
    )  # a doc about Dockerfiles is still named so
    kinds = {f.path for f in _load(tmp_path).files}
    assert {"Dockerfile", "Dockerfile.prod", "api.Dockerfile", "Containerfile"} <= kinds


def test_evidence_paths_are_relative_and_posix(tmp_path: Path) -> None:
    _write(tmp_path, "a/b/ns.yaml", "apiVersion: v1\nkind: Namespace\nmetadata: {name: n}\n")
    (item,) = _load(tmp_path).inventory()
    assert item["path"] == "a/b/ns.yaml"
    assert not Path(item["path"]).is_absolute()
