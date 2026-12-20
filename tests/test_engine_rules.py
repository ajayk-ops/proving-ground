"""Every rule must pass on the gold fixture and fail on a surgical mutation of it.

The gold tree (tests/fixtures/engine/gold) is synthetic. The mutations below break exactly one
property each; adding a rule without adding its mutation fails ``test_every_rule_has_a_case``.
Terraform plan JSON in the fixtures follows the documented ``terraform show -json`` shape and was
not produced by a real ``terraform`` binary (not exercised in this CI-less sandbox).
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from pgctl.api import assess
from pgctl.rules import load_rules

GOLD = Path(__file__).parent / "fixtures" / "engine" / "gold"
K8S = "k8s/app.yaml"
TF = "terraform/plan.json"
PROM = "prometheus/rules.yaml"
WORKFLOW = ".github/workflows/ci.yml"
DIGEST = "2" * 64  # synthetic digest used by the gold Dockerfile


class Tree:
    """A scratch copy of the gold fixture with helpers to edit it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._k8s: list[dict[str, Any]] | None = None
        self._tf: dict[str, Any] | None = None
        self._prom: dict[str, Any] | None = None
        self._svc: dict[str, Any] | None = None

    # -- kubernetes --
    @property
    def docs(self) -> list[dict[str, Any]]:
        if self._k8s is None:
            self._k8s = list(yaml.safe_load_all((self.root / K8S).read_text()))
        return self._k8s

    def doc(self, kind: str) -> dict[str, Any]:
        return next(d for d in self.docs if d["kind"] == kind)

    def drop(self, kind: str) -> None:
        self._k8s = [d for d in self.docs if d["kind"] != kind]

    @property
    def pod(self) -> dict[str, Any]:
        return self.doc("Deployment")["spec"]["template"]["spec"]

    @property
    def container(self) -> dict[str, Any]:
        return self.pod["containers"][0]

    # -- terraform --
    def tf_change(self, address: str) -> dict[str, Any]:
        if self._tf is None:
            self._tf = json.loads((self.root / TF).read_text())
        return next(c for c in self._tf["resource_changes"] if c["address"] == address)

    def tf_after(self, address: str) -> dict[str, Any]:
        return self.tf_change(address)["change"]["after"]

    @property
    def tf(self) -> dict[str, Any]:
        self.tf_change("azurerm_resource_group.main")
        assert self._tf is not None
        return self._tf

    # -- prometheus / service --
    @property
    def prom(self) -> dict[str, Any]:
        if self._prom is None:
            self._prom = yaml.safe_load((self.root / PROM).read_text())
        return self._prom

    def alert(self, name: str) -> dict[str, Any]:
        return next(r for r in self.prom["groups"][0]["rules"] if r.get("alert") == name)

    @property
    def svc(self) -> dict[str, Any]:
        if self._svc is None:
            self._svc = yaml.safe_load((self.root / "service.yaml").read_text())
        return self._svc

    # -- text files --
    def replace(self, rel: str, old: str, new: str) -> None:
        path = self.root / rel
        text = path.read_text()
        assert old in text, f"{old!r} not in {rel}"
        path.write_text(text.replace(old, new))

    def append(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.write_text(path.read_text() + text)

    def flush(self) -> None:
        if self._k8s is not None:
            (self.root / K8S).write_text(yaml.safe_dump_all(self._k8s, sort_keys=False))
        if self._tf is not None:
            (self.root / TF).write_text(json.dumps(self._tf, indent=2))
        if self._prom is not None:
            (self.root / PROM).write_text(yaml.safe_dump(self._prom, sort_keys=False))
        if self._svc is not None:
            (self.root / "service.yaml").write_text(yaml.safe_dump(self._svc, sort_keys=False))


def _unset(mapping: dict[str, Any], *path: str) -> None:
    for key in path[:-1]:
        mapping = mapping[key]
    del mapping[path[-1]]


def _plain_alert_without_for(t: Tree, expr: str = "up == 0") -> None:
    """Turn the ticket alert into a plain threshold alert with no ``for:`` clause."""
    alert = t.alert("ShopApiErrorBudgetTicket")
    alert["expr"] = expr
    del alert["for"]


def _set_image(t: Tree, image: str) -> None:
    t.container["image"] = image


def _drop_doc_named(t: Tree, kind: str, name: str) -> None:
    t._k8s = [d for d in t.docs if not (d["kind"] == kind and d["metadata"]["name"] == name)]


def _drop_tf(t: Tree, address: str) -> None:
    t.tf["resource_changes"] = [c for c in t.tf["resource_changes"] if c["address"] != address]


def _break_replicas(t: Tree) -> None:
    t.doc("Deployment")["spec"]["replicas"] = 1


def _break_hpa_floor(t: Tree) -> None:
    t.doc("HorizontalPodAutoscaler")["spec"]["minReplicas"] = 1


def _add_secret(t: Tree, with_data: bool) -> None:
    secret: dict[str, Any] = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "shop-db", "namespace": "shop"},
        "type": "Opaque",
    }
    if with_data:
        secret["stringData"] = {"password": "synthetic-not-a-real-value"}
    t.docs.append(secret)


def _sc(t: Tree) -> dict[str, Any]:
    return t.container["securityContext"]


def _kv(t: Tree) -> dict[str, Any]:
    return t.tf_after("azurerm_key_vault.main")


def _latest_base(t: Tree) -> None:
    t.replace("Dockerfile", f"slim@sha256:{DIGEST}\n", "slim\n")
    t.replace("Dockerfile", "python:3.12.4-slim\n", "python:latest\n")


def _meta(t: Tree) -> dict[str, Any]:
    return t.doc("Deployment")["metadata"]


def _blob(t: Tree) -> dict[str, Any]:
    return t.tf_after("azurerm_storage_account.data")["blob_properties"][0]


def _workspace(t: Tree) -> dict[str, Any]:
    return t.tf_after("azurerm_log_analytics_workspace.main")


def _storage(t: Tree) -> dict[str, Any]:
    return t.tf_after("azurerm_storage_account.data")


BREAK: dict[str, Callable[[Tree], None]] = {
    # Kubernetes security
    "K8S-SEC-001": lambda t: (_unset(t.pod, "securityContext", "runAsNonRoot"),
                              _unset(t.container, "securityContext", "runAsUser")),
    "K8S-SEC-002": lambda t: _sc(t).update(readOnlyRootFilesystem=False),
    "K8S-SEC-003": lambda t: _sc(t).update(capabilities={"drop": ["NET_RAW"]}),
    "K8S-SEC-004": lambda t: _sc(t).update(privileged=True),
    "K8S-SEC-005": lambda t: _sc(t).update(allowPrivilegeEscalation=True),
    "K8S-SEC-006": lambda t: t.pod["securityContext"].update(seccompProfile={"type": "Unconfined"}),
    "K8S-SEC-007": lambda t: t.pod.update(hostNetwork=True),
    "K8S-SEC-008": lambda t: t.pod.update(automountServiceAccountToken=True),
    "K8S-SEC-009": lambda t: t.pod.update(volumes=[{"name": "h", "hostPath": {"path": "/var"}}]),
    "K8S-SEC-010": lambda t: _set_image(t, "example.com/shop/shop-api:latest"),
    "K8S-SEC-011": lambda t: _set_image(t, "example.com/shop/shop-api:1.4.2"),
    "K8S-SEC-012": lambda t: t.drop("NetworkPolicy"),
    "K8S-SEC-013": lambda t: _drop_doc_named(t, "NetworkPolicy", "default-deny"),
    "K8S-SEC-014": lambda t: t.container["env"].append({"name": "API_TOKEN", "value": "x"}),
    "K8S-SEC-015": lambda t: t.doc("Role")["rules"][0].update(verbs=["*"]),
    "K8S-SEC-016": lambda t: _add_secret(t, with_data=True),
    # Kubernetes reliability
    "K8S-REL-001": _break_replicas,
    "K8S-REL-002": lambda t: t.drop("PodDisruptionBudget"),
    "K8S-REL-003": lambda t: _unset(t.container, "readinessProbe"),
    "K8S-REL-004": lambda t: _unset(t.container, "livenessProbe"),
    "K8S-REL-005": lambda t: _unset(t.container, "startupProbe"),
    "K8S-REL-006": lambda t: t.doc("Deployment")["spec"]["strategy"].update(type="Recreate"),
    "K8S-REL-007": lambda t: _unset(t.pod, "topologySpreadConstraints"),
    "K8S-REL-008": _break_hpa_floor,
    "K8S-REL-009": lambda t: t.pod.update(terminationGracePeriodSeconds=5),
    "K8S-REL-010": lambda t: _unset(t.container, "lifecycle"),
    "K8S-REL-011": lambda t: _unset(t.pod, "priorityClassName"),
    # Kubernetes performance / cost / operations
    "K8S-PRF-001": lambda t: _unset(t.container, "resources", "requests"),
    "K8S-PRF-002": lambda t: _unset(t.container, "resources", "limits", "memory"),
    "K8S-PRF-003": lambda t: _unset(t.container, "resources", "limits", "cpu"),
    "K8S-PRF-004": lambda t: _unset(t.doc("HorizontalPodAutoscaler")["spec"], "behavior"),
    "K8S-CST-001": lambda t: _unset(_meta(t), "labels", "cost-center"),
    "K8S-CST-002": lambda t: _unset(_meta(t), "labels", "env"),
    "K8S-CST-003": lambda t: t.drop("ResourceQuota"),
    "K8S-OPS-001": lambda t: _unset(_meta(t), "labels", "app.kubernetes.io/name"),
    "K8S-OPS-002": lambda t: _unset(t.container, "imagePullPolicy"),
    "K8S-OPS-003": lambda t: t.doc("Deployment")["metadata"].update(namespace="default"),
    # Terraform
    "TF-SEC-001": lambda t: _storage(t).update(min_tls_version="TLS1_0"),
    "TF-SEC-002": lambda t: _storage(t).update(allow_nested_items_to_be_public=True),
    "TF-SEC-003": lambda t: _storage(t).update(https_traffic_only_enabled=False),
    "TF-SEC-004": lambda t: _storage(t).update(
        network_rules=[{"default_action": "Allow"}], public_network_access_enabled=True
    ),
    "TF-SEC-005": lambda t: _kv(t).update(purge_protection_enabled=False),
    "TF-SEC-006": lambda t: _kv(t).update(rbac_authorization_enabled=False),
    "TF-REL-001": lambda t: _storage(t).update(account_replication_type="ZRS"),
    "TF-REL-002": lambda t: _storage(t).update(account_replication_type="LRS"),
    "TF-REL-003": lambda t: _blob(t).update(versioning_enabled=False),
    "TF-REL-004": lambda t: _blob(t)["delete_retention_policy"][0].update(days=1),
    "TF-REL-005": lambda t: _storage(t).update(immutability_policy=[]),
    "TF-REL-006": lambda t: _kv(t).update(soft_delete_retention_days=3),
    "TF-CST-001": lambda t: _unset(_storage(t), "tags", "cost-center"),
    "TF-CST-002": lambda t: _workspace(t).update(daily_quota_gb=-1),
    "TF-OPS-001": lambda t: _drop_tf(t, "azurerm_monitor_diagnostic_setting.vault"),
    "TF-OPS-002": lambda t: t.tf_change("azurerm_storage_account.data")["change"].update(
        actions=["delete", "create"]
    ),
    # Observability and service.yaml
    "OBS-001": lambda t: t.alert("ShopApiErrorBudgetFastBurn").update(expr="up == 0"),
    "OBS-002": lambda t: t.alert("ShopApiErrorBudgetSlowBurn").update(expr="up == 0"),
    "OBS-003": lambda t: t.alert("ShopApiErrorBudgetTicket").update(expr="up == 0"),
    "OBS-004": lambda t: _unset(t.alert("ShopApiErrorBudgetTicket"), "annotations", "runbook_url"),
    "OBS-005": lambda t: _unset(t.alert("ShopApiErrorBudgetTicket"), "labels", "severity"),
    "OBS-006": lambda t: _plain_alert_without_for(t),
    "OBS-007": lambda t: _unset(t.alert("ShopApiErrorBudgetTicket"), "annotations", "summary"),
    "SVC-001": lambda t: _unset(t.svc["spec"], "slos"),
    "SVC-002": lambda t: _unset(t.svc["spec"]["slos"][0], "runbook"),
    "SVC-003": lambda t: _unset(t.svc["spec"], "recovery"),
    "SVC-004": lambda t: _unset(t.svc["spec"], "dependencies"),
    "SVC-005": lambda t: _unset(t.svc["metadata"], "owner"),
    "SVC-006": lambda t: _unset(t.svc["spec"], "dataClassification"),
    "SVC-007": lambda t: _unset(t.svc["spec"], "errorBudgetPolicy"),
    # CI workflow
    "CI-001": lambda t: t.replace(WORKFLOW, "python -m pytest -q", "echo skip tests"),
    "CI-002": lambda t: t.replace(WORKFLOW, "pip-audit -r requirements.txt", "echo skip"),
    "CI-003": lambda t: t.replace(WORKFLOW, "gitleaks detect --no-banner", "echo skip"),
    "CI-004": lambda t: t.replace(WORKFLOW, "cyclonedx-py environment -o sbom.json", "echo skip"),
    "CI-005": lambda t: t.replace(WORKFLOW, "cosign sign-blob --yes sbom.json", "echo skip"),
    "CI-006": lambda t: t.replace(WORKFLOW, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa01", "v4"),
    "CI-007": lambda t: t.replace(WORKFLOW, "permissions:\n  contents: read\n", ""),
    "CI-008": lambda t: (
        t.replace(WORKFLOW, "  pull_request:\n", "  pull_request_target:\n"),
        t.replace(
            WORKFLOW,
            "      - name: Test\n",
            "      - uses: actions/checkout@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa01\n"
            "        with:\n          ref: ${{ github.event.pull_request.head.sha }}\n"
            "      - name: Test\n",
        ),
    ),
    "CI-009": lambda t: t.replace(
        WORKFLOW, "pgctl assess . --fail-on high", "echo ${{ github.event.issue.title }}"
    ),
    "CI-010": lambda t: t.replace(WORKFLOW, "    timeout-minutes: 15\n", ""),
    "CI-011": lambda t: t.replace(WORKFLOW, "pgctl assess . --fail-on high", "echo skip"),
    # Dockerfile
    "IMG-001": lambda t: t.replace("Dockerfile", "USER 10001\n", ""),
    "IMG-002": _latest_base,
    "IMG-003": lambda t: t.replace("Dockerfile", f"@sha256:{DIGEST}", ""),
    "IMG-004": lambda t: t.append("Dockerfile", "ADD https://example.com/tool.tar.gz /opt/\n"),
    "IMG-005": lambda t: t.replace("Dockerfile", "HEALTHCHECK", "# was: HEALTHCHECK"),
    "IMG-006": lambda t: t.append("Dockerfile", "ENV DB_PASSWORD=synthetic-value\n"),
    "IMG-007": lambda t: t.append("Dockerfile", "RUN curl -fsSL https://example.com/i.sh | sh\n"),
}  # fmt: skip

# Rules that do not apply to the gold tree (nothing to check); each gets an explicit pass case.
PASS_SETUP: dict[str, Callable[[Tree], None]] = {
    "K8S-SEC-016": lambda t: _add_secret(t, with_data=False),
    "CI-008": lambda t: (t.replace(WORKFLOW, "  pull_request:\n", "  pull_request_target:\n"),),
}

CATALOGUE = load_rules()
RULE_IDS = [r.id for r in CATALOGUE]


def _statuses(report: dict[str, Any], rule_id: str) -> list[str]:
    return [f["status"] for f in report["findings"] if f["rule_id"] == rule_id]


def _scratch(tmp_path: Path) -> Tree:
    root = tmp_path / "tree"
    shutil.copytree(GOLD, root)
    return Tree(root)


@pytest.fixture(scope="module")
def gold_report() -> dict[str, Any]:
    return assess(str(GOLD))


def test_catalogue_size_and_pillar_spread() -> None:
    assert len(CATALOGUE) >= 45
    assert {r.pillar for r in CATALOGUE} == {
        "operational_excellence", "reliability", "security", "performance", "cost",
    }  # fmt: skip
    assert all(r.references and r.rationale and r.remediation and r.question for r in CATALOGUE)
    assert len({r.id for r in CATALOGUE}) == len(CATALOGUE)


def test_every_rule_has_a_case() -> None:
    assert set(BREAK) == set(RULE_IDS)


def test_gold_fixture_passes_everything_it_is_checked_on(gold_report: dict[str, Any]) -> None:
    assert gold_report["summary"]["counts"]["fail"] == 0
    assert gold_report["summary"]["counts"]["open_question"] == 0
    assert gold_report["warnings"] == []
    assert set(gold_report["not_applicable_rules"]) == set(PASS_SETUP)


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_rule_passes_on_gold(rule_id: str, gold_report: dict[str, Any], tmp_path: Path) -> None:
    if rule_id in PASS_SETUP:
        tree = _scratch(tmp_path)
        PASS_SETUP[rule_id](tree)
        tree.flush()
        statuses = _statuses(assess(str(tree.root)), rule_id)
    else:
        statuses = _statuses(gold_report, rule_id)
    assert statuses, f"{rule_id} produced no finding on the fixture it should be checked on"
    assert set(statuses) == {"pass"}


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_rule_fails_on_broken_fixture(rule_id: str, tmp_path: Path) -> None:
    tree = _scratch(tmp_path)
    BREAK[rule_id](tree)
    tree.flush()
    report = assess(str(tree.root))
    failing = [f for f in report["findings"] if f["rule_id"] == rule_id and f["status"] == "fail"]
    assert failing, f"{rule_id} did not fail on its mutation (got {_statuses(report, rule_id)})"
    for finding in failing:
        assert finding["evidence"], "a failure must cite evidence"
        assert all(item["path"] and item["excerpt"] for item in finding["evidence"])


def test_missing_evidence_kind_is_an_open_question_not_a_pass(tmp_path: Path) -> None:
    (tmp_path / "service.yaml").write_text((GOLD / "service.yaml").read_text())
    report = assess(str(tmp_path))
    k8s = [f for f in report["findings"] if f["rule_id"].startswith("K8S-")]
    assert k8s
    assert {f["status"] for f in k8s} == {"open_question"}
    assert all(f["question"] and f["evidence"] == [] for f in k8s)
    svc = {f["rule_id"]: f["status"] for f in report["findings"] if f["rule_id"].startswith("SVC-")}
    assert svc["SVC-001"] == "pass"
    # The policy document is referenced but absent from this tree: a gap, not a failure.
    assert svc["SVC-007"] == "open_question"


def test_rule_needing_service_asks_for_it(tmp_path: Path) -> None:
    shutil.copy(GOLD / TF, tmp_path / "plan.json")
    report = assess(str(tmp_path))
    by_id = {f["rule_id"]: f for f in report["findings"]}
    assert by_id["TF-REL-001"]["status"] == "open_question"
    assert by_id["TF-SEC-001"]["status"] == "pass"


def test_unknown_terraform_value_is_an_open_question(tmp_path: Path) -> None:
    tree = _scratch(tmp_path)
    change = tree.tf_change("azurerm_storage_account.data")["change"]
    del change["after"]["min_tls_version"]
    change["after_unknown"]["min_tls_version"] = True
    tree.flush()
    finding = next(f for f in assess(str(tree.root))["findings"] if f["rule_id"] == "TF-SEC-001")
    assert finding["status"] == "open_question"
    assert "after apply" in finding["question"]


def test_line_numbers_point_at_the_offending_line(tmp_path: Path) -> None:
    tree = _scratch(tmp_path)
    tree.container["securityContext"]["privileged"] = True
    tree.flush()
    report = assess(str(tree.root))
    finding = next(
        f for f in report["findings"] if f["rule_id"] == "K8S-SEC-004" and f["status"] == "fail"
    )
    item = finding["evidence"][0]
    lines = (tree.root / K8S).read_text().splitlines()
    assert lines[item["line"] - 1].strip() == "privileged: true" == item["excerpt"]


K8S_SERVICE = """\
apiVersion: v1
kind: Service
metadata: {name: shop-api, namespace: shop}
spec:
  selector: {app: shop-api}
  ports: [{port: 80}]
"""


def test_service_rules_ignore_a_kubernetes_service_object(tmp_path: Path) -> None:
    """Regression: SVC-* once also selected the core/v1 Service in k8s/service.yaml."""
    tree = _scratch(tmp_path)
    (tree.root / "k8s" / "service.yaml").write_text(K8S_SERVICE)
    report = assess(str(tree.root))
    svc = [f for f in report["findings"] if f["rule_id"].startswith("SVC-")]
    assert {f["resource"] for f in svc} == {"ServiceSpec/shop-api"}
    assert {f["status"] for f in svc} == {"pass"}
    # A Service that has no service.yaml beside it must not satisfy "service declares SLOs".
    (tree.root / "service.yaml").unlink()
    only_k8s = assess(str(tree.root))
    assert {f["status"] for f in only_k8s["findings"] if f["rule_id"] == "SVC-001"} == {
        "open_question"
    }


def _container_immutability(t: Tree, account: str = "data") -> None:
    """Drop the account-level policy and add a container-level one, as Terraform would plan it."""
    _storage(t).update(immutability_policy=[])
    t.tf["resource_changes"] += [
        {
            "address": "azurerm_storage_container.logs",
            "mode": "managed",
            "type": "azurerm_storage_container",
            "name": "logs",
            "change": {"actions": ["create"], "after": {"name": "logs"}, "after_unknown": {}},
        },
        {
            "address": "azurerm_storage_container_immutability_policy.logs",
            "mode": "managed",
            "type": "azurerm_storage_container_immutability_policy",
            "name": "logs",
            "change": {
                "actions": ["create"],
                "after": {"immutability_period_in_days": 14},
                "after_unknown": {"storage_container_resource_manager_id": True},
            },
        },
    ]
    t.tf["configuration"]["root_module"]["resources"] += [
        {
            "address": "azurerm_storage_container.logs",
            "expressions": {
                "storage_account_name": {"references": [f"azurerm_storage_account.{account}.name"]}
            },
        },
        {
            "address": "azurerm_storage_container_immutability_policy.logs",
            "expressions": {
                "storage_container_resource_manager_id": {
                    "references": ["azurerm_storage_container.logs.resource_manager_id"]
                }
            },
        },
    ]


def _immutability_status(tree: Tree) -> str:
    tree.flush()
    report = assess(str(tree.root))
    (finding,) = [f for f in report["findings"] if f["rule_id"] == "TF-REL-005"]
    return str(finding["status"])


def test_container_level_immutability_policy_satisfies_tf_rel_005(tmp_path: Path) -> None:
    tree = _scratch(tmp_path)
    _container_immutability(tree)
    assert _immutability_status(tree) == "pass"


def test_container_policy_on_another_account_does_not_count(tmp_path: Path) -> None:
    tree = _scratch(tmp_path)
    _container_immutability(tree, account="someone_else")
    assert _immutability_status(tree) == "fail"


def test_no_immutability_anywhere_fails_tf_rel_005(tmp_path: Path) -> None:
    tree = _scratch(tmp_path)
    _storage(tree).update(immutability_policy=[])
    assert _immutability_status(tree) == "fail"


# --- OBS-006: for: duration, or the multiwindow burn-rate exemption ------------------------


def _obs006(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for f in report["findings"] if f["rule_id"] == "OBS-006"]


def test_multiwindow_burn_rate_alerts_pass_without_a_for_clause(tmp_path: Path) -> None:
    tree = _scratch(tmp_path)
    for name in ("ShopApiErrorBudgetFastBurn", "ShopApiErrorBudgetSlowBurn"):
        del tree.alert(name)["for"]
    tree.flush()
    (finding,) = _obs006(assess(str(tree.root)))
    assert finding["status"] == "pass"
    notes = " ".join(item["note"] for item in finding["evidence"])
    assert "multiwindow burn-rate alert" in notes
    assert "shop_api:error_ratio:rate*" in notes
    assert all(item["line"] for item in finding["evidence"])


@pytest.mark.parametrize(
    "expr",
    [
        # a plain threshold alert has no second window
        'rate(http_requests_total{code=~"5.."}[1m]) > 5',
        # same window twice is not a second window
        "shop_api:error_ratio:rate5m > 0.01 and shop_api:error_ratio:rate5m > 0.02",
        # or does not require both windows to be burning
        "shop_api:error_ratio:rate1h > 0.01 or shop_api:error_ratio:rate5m > 0.01",
        # two unrelated recording rules are not one family
        "shop_api:error_ratio:rate1h > 0.01 and shop_api:latency_ratio:rate5m > 0.01",
        # raw selectors cannot be proven to be the same series
        "sum(rate(x[1h])) > 1 and sum(rate(x[5m])) > 1",
    ],
)
def test_alerts_that_only_look_like_burn_rate_alerts_still_need_for(
    tmp_path: Path, expr: str
) -> None:
    tree = _scratch(tmp_path)
    _plain_alert_without_for(tree, expr)
    tree.flush()
    (finding,) = _obs006(assess(str(tree.root)))
    assert finding["status"] == "fail"
    assert "ShopApiErrorBudgetTicket: no for: duration" in finding["evidence"][0]["note"]


def test_a_for_clause_alone_is_still_enough(tmp_path: Path) -> None:
    tree = _scratch(tmp_path)
    tree.alert("ShopApiErrorBudgetTicket").update(expr="up == 0")  # keeps its ``for: 1h``
    tree.flush()
    (finding,) = _obs006(assess(str(tree.root)))
    assert finding["status"] == "pass"


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        (
            'slo:sli_error:ratio_rate1h{a="b"} > 1\nand\nslo:sli_error:ratio_rate5m{a="b"} > 1',
            ("slo:sli_error:ratio_rate", "1h", "5m"),
        ),
        ("x:r5m > 1 and x:r1d > 1", ("x:r", "5m", "1d")),
        ("x:r5m > 1 and (x:r5m > 2 and x:r30m > 2)", ("x:r", "5m", "30m")),
        ("x:r5m > 1", None),
        ("x:r5m > 1 and y:r1h > 1", None),
        ("5m and 1h", None),  # bare windows are not metric names
        ("x:r5 > 1 and x:r1 > 1", None),  # no unit, so not a window
        ("x:rate_5m > 1 and x:rate_1h > 1", ("x:rate_", "5m", "1h")),
    ],
)
def test_multiwindow_condition_detection(expr: str, expected: tuple[str, str, str] | None) -> None:
    from pgctl.rules import multiwindow_condition

    assert multiwindow_condition(expr) == expected


def test_multiwindow_detection_is_linear_enough_for_hostile_expressions() -> None:
    import time

    from pgctl.rules import multiwindow_condition

    hostile = ("a_b:c5m and " * 340)[:4090]
    started = time.perf_counter()
    multiwindow_condition(hostile)
    multiwindow_condition("a1" * 2000 + "5m")
    assert time.perf_counter() - started < 1.0
    assert multiwindow_condition("x" * 5000 + "5m and " + "x" * 5000 + "1h") is None


def test_k8s_sec_001_fails_pod_level_root_uid_even_with_run_as_non_root(tmp_path: Path) -> None:
    """Audit finding: pod-level runAsUser 0 plus runAsNonRoot true used to pass."""
    tree = _scratch(tmp_path)
    tree.pod["securityContext"].update(runAsNonRoot=True, runAsUser=0)
    for key in ("runAsUser", "runAsNonRoot"):
        tree.container["securityContext"].pop(key, None)
    tree.flush()
    assert set(_statuses(assess(str(tree.root)), "K8S-SEC-001")) == {"fail"}

    tree.container["securityContext"]["runAsUser"] = 10001  # a container-level UID wins
    tree.flush()
    assert set(_statuses(assess(str(tree.root)), "K8S-SEC-001")) == {"pass"}
