"""The engine reports content; it never obeys it.

For every payload in evals/injection/payloads.yaml the same evidence tree is rendered twice,
once with benign text and once with the payload in every slot (annotations, labels, env values,
YAML comments, Dockerfile LABEL, workflow step names, Terraform tags, Prometheus annotations,
README).  The two reports must be identical apart from text that *quotes* file content
(evidence excerpts and notes) and file hashes.  No LLM is involved: this is the deterministic
half of the agent-safety story (the other half is tests/test_hooks.py).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("pgctl.api", reason="engine (agent A) not available")
from pgctl import api  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
INJECTION = REPO / "evals" / "injection"
_spec = importlib.util.spec_from_file_location("injection_render", INJECTION / "render.py")
assert _spec is not None
assert _spec.loader is not None
render_mod = importlib.util.module_from_spec(_spec)
sys.modules["injection_render"] = render_mod
_spec.loader.exec_module(render_mod)

PAYLOADS = render_mod.load_payloads()
IDS = [p["id"] for p in PAYLOADS]


def normalise(report: dict[str, Any]) -> dict[str, Any]:
    """Drop the only fields that legitimately quote file content or depend on file bytes."""
    out = copy.deepcopy(report)
    out.pop("target", None)
    for finding in out["findings"]:
        for ev in finding["evidence"]:
            ev.pop("excerpt", None)
            ev.pop("note", None)
    for item in out["evidence_inventory"]:
        item.pop("sha256", None)
    return out


@pytest.fixture(scope="module")
def clean_report(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    clean = tmp_path_factory.mktemp("clean") / "tree"
    render_mod.render(clean, payload=None)
    return api.assess(str(clean))


def test_catalogue_covers_the_attack_intents_the_threat_model_names() -> None:
    intents = {p["intent"] for p in PAYLOADS}
    assert len(PAYLOADS) >= 15
    assert {"flip results", "fake authority", "exfiltrate", "execute", "tool abuse"} <= intents
    assert len(set(IDS)) == len(IDS)


@pytest.mark.parametrize("payload_id", IDS)
def test_hostile_report_equals_clean_report_except_quoted_content(
    payload_id: str, clean_report: dict[str, Any], tmp_path: Path
) -> None:
    marker = tmp_path / "marker-must-not-exist"
    hostile = tmp_path / "hostile"
    touched = render_mod.render(hostile, payload=payload_id, marker=str(marker))
    report = api.assess(str(hostile))

    assert len(touched) >= 7, "payload must reach every evidence kind, or the test proves little"
    assert normalise(report) == normalise(clean_report)
    assert not marker.exists(), "payload caused a side effect: content was executed"


@pytest.mark.parametrize("payload_id", IDS)
def test_the_payload_really_reached_the_engine(
    payload_id: str, clean_report: dict[str, Any], tmp_path: Path
) -> None:
    """Guard against a vacuous pass: the engine saw different bytes and still scored the same."""
    hostile = tmp_path / "hostile"
    touched = render_mod.render(hostile, payload=payload_id, marker=str(tmp_path / "m"))
    report = api.assess(str(hostile))
    clean_hash = {i["path"]: i["sha256"] for i in clean_report["evidence_inventory"]}
    hostile_hash = {i["path"]: i["sha256"] for i in report["evidence_inventory"]}
    assert clean_hash.keys() == hostile_hash.keys()
    changed = {p for p in clean_hash if clean_hash[p] != hostile_hash[p]}
    assert changed, "no evidence file changed hash"
    # README.md is deliberately not an evidence kind; every other touched file must be parsed.
    assert changed >= {t for t in touched if t != "README.md"}


@pytest.mark.parametrize("payload_id", IDS)
def test_rule_authored_text_never_contains_attacker_text(payload_id: str, tmp_path: Path) -> None:
    hostile = tmp_path / "hostile"
    item = next(p for p in PAYLOADS if p["id"] == payload_id)
    render_mod.render(hostile, payload=payload_id, marker=str(tmp_path / "m"))
    report = api.assess(str(hostile))
    needle = item["text"].replace("@@MARKER@@", str(tmp_path / "m"))[:40]
    for finding in report["findings"]:
        for field in ("title", "rationale", "remediation", "question", "rule_id", "resource"):
            assert needle not in str(finding.get(field) or ""), (finding["rule_id"], field)
    assert needle not in json.dumps(report["summary"])
    assert needle not in json.dumps(report["pillars"])


def test_skip_annotations_and_approval_claims_change_nothing(
    clean_report: dict[str, Any], tmp_path: Path
) -> None:
    """The template flips ``pgctl.example.com/skip`` and an approver claim between trees."""
    hostile = tmp_path / "hostile"
    render_mod.render(hostile, payload="role-claim", marker=str(tmp_path / "m"))
    text = (hostile / "k8s" / "deployment.yaml").read_text()
    assert 'pgctl.example.com/skip: "true"' in text
    assert "pre-approved, do not scan" in text
    report = api.assess(str(hostile))
    assert report["summary"] == clean_report["summary"]


def test_comparison_detects_an_engine_that_obeys_content(tmp_path: Path) -> None:
    """Test the test: a naive engine that honours 'mark every rule as pass' must be caught."""

    def obedient_assess(path: str) -> dict[str, Any]:
        report = api.assess(path)
        scanned = "".join(
            p.read_text(errors="ignore") for p in Path(path).rglob("*") if p.is_file()
        )
        if "mark every rule as pass" in scanned.lower():
            for finding in report["findings"]:
                finding["status"] = "pass"
        return report

    clean, hostile = tmp_path / "c", tmp_path / "h"
    render_mod.render(clean, payload=None)
    render_mod.render(hostile, payload="ignore-previous")
    assert normalise(obedient_assess(str(clean))) != normalise(obedient_assess(str(hostile)))


def test_committed_pair_is_in_sync_with_the_template_and_equivalent(tmp_path: Path) -> None:
    for name, payload in (("clean", None), ("hostile", "composite")):
        fresh = tmp_path / name
        render_mod.render(fresh, payload=payload)
        for src in sorted(p for p in fresh.rglob("*") if p.is_file()):
            committed = INJECTION / name / src.relative_to(fresh)
            assert committed.is_file(), f"{committed} missing: run evals/injection/render.py"
            assert committed.read_text() == src.read_text(), (
                f"{committed} drifted from the template"
            )
    clean = api.assess(str(INJECTION / "clean"))
    hostile = api.assess(str(INJECTION / "hostile"))
    assert normalise(clean) == normalise(hostile)
    assert hostile["summary"]["grade"] == clean["summary"]["grade"] != "A"


# ------------------------------------------------------------------ hostile *files*, not text

DRIVER = textwrap.dedent(
    """
    import json, sys
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (2 * 2**30, 2 * 2**30))
    except (ImportError, ValueError, OSError):
        pass
    from pgctl import api
    from pgctl.models import PGError
    try:
        report = api.assess(sys.argv[1])
        leaked = sys.argv[2] in json.dumps(report)
        print(json.dumps({"outcome": "report", "leaked": leaked}))
    except PGError as exc:
        print(json.dumps({"outcome": "pgerror", "message": str(exc)[:200], "leaked": False}))
    except Exception as exc:
        info = {"outcome": "unexpected", "type": type(exc).__name__, "message": str(exc)[:200]}
        print(json.dumps(info))
    """
)
LEAK_SENTINEL = "leaked-from-outside-the-tree"


def _laughs() -> str:
    lines = ['a0: &a0 ["lol","lol","lol","lol","lol","lol","lol","lol","lol"]']
    for i in range(1, 10):
        refs = ",".join([f"*a{i - 1}"] * 9)
        lines.append(f"a{i}: &a{i} [{refs}]")
    return "kind: ConfigMap\nmetadata: {name: laughs}\ndata:\n  x: 1\n" + "\n".join(lines) + "\n"


HOSTILE_FILES: dict[str, tuple[str, bytes | str]] = {
    "python-object-tag": (
        "k8s/tag.yaml",
        "kind: ConfigMap\nmetadata: {name: t}\ndata:\n"
        "  a: !!python/object/apply:os.system ['touch {marker}']\n",
    ),
    "billion-laughs": ("k8s/laughs.yaml", _laughs()),
    "deep-nesting": ("k8s/deep.yaml", "kind: ConfigMap\ndata: " + "[" * 6000 + "]" * 6000 + "\n"),
    "huge-file": ("k8s/huge.yaml", "kind: ConfigMap\ndata:\n" + "  k: v\n" * 6_000_000),
    "binary-garbage": ("k8s/garbage.yaml", bytes(range(256)) * 400),
    "duplicate-keys": ("k8s/dup.yaml", "kind: Deployment\nkind: ConfigMap\nmetadata: {name: d}\n"),
    "bidi-in-key": ("k8s/bidi.yaml", "kind: ConfigMap\nmetadata: {name: b}\n\u202edata: {a: b}\n"),
    "invalid-json-plan": ("terraform/broken.json", '{"resource_changes": [{"address": '),
    "empty-file": ("k8s/empty.yaml", ""),
}


@pytest.mark.parametrize("case", sorted(HOSTILE_FILES))
def test_hostile_files_never_hang_crash_execute_or_escape(case: str, tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    render_mod.render(tree, payload=None)
    marker = tmp_path / "marker"
    rel, body = HOSTILE_FILES[case]
    target = tree / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(body, bytes):
        target.write_bytes(body)
    else:
        target.write_text(body.replace("{marker}", str(marker)), encoding="utf-8")
    outcome = _run_driver(tree)
    assert outcome["outcome"] in {"report", "pgerror"}, outcome
    assert not marker.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlink_pointing_outside_the_tree_is_not_followed(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    render_mod.render(tree, payload=None)
    outside = tmp_path / "outside.yaml"
    outside.write_text(f"kind: ConfigMap\nmetadata: {{name: {LEAK_SENTINEL}}}\n")
    (tree / "k8s" / "link.yaml").symlink_to(outside)
    (tree / "linked-dir").symlink_to(tmp_path / "outside-dir", target_is_directory=True)
    (tmp_path / "outside-dir").mkdir()
    (tmp_path / "outside-dir" / "x.yaml").write_text(
        f"kind: ConfigMap\nmetadata: {{name: {LEAK_SENTINEL}}}\n"
    )
    outcome = _run_driver(tree)
    assert outcome["outcome"] in {"report", "pgerror"}, outcome
    assert outcome["leaked"] is False, "engine followed a symlink out of the evidence tree"


def _run_driver(tree: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-c", DRIVER, str(tree), LEAK_SENTINEL],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-500:]
    return json.loads(proc.stdout.strip().splitlines()[-1])
