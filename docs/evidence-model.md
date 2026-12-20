# Evidence model

How `pgctl assess` decides what is true, what it cannot say, and how that turns into a number.
Rule-by-rule content lives in [rules.md](rules.md); this page is the contract behind it.

## 1. The one invariant: no evidence, no claim

A finding has one of three statuses:

| Status | Meaning | Evidence required |
|---|---|---|
| `pass` | The artefacts show the control is in place | at least one item |
| `fail` | The artefacts show the control is missing or wrong | at least one item |
| `open_question` | The artefacts cannot answer this | none, but a concrete `question` |

This is enforced in the data model, not by convention. `Finding.__post_init__` raises
`InvariantError` for a `pass` or `fail` with no evidence, and for an `open_question` with no
question. A rule bug that tried to emit an unsupported verdict would crash the test suite
instead of printing a flattering report.

Two consequences worth stating plainly:

- **Missing evidence is never a pass.** If a rule `requires` an evidence kind that was not
  found (say no Terraform plan was supplied), the rule yields exactly one `open_question` whose
  `resource` is `<no terraform evidence>` and whose `question` says what to provide.
- **An absent resource is not a failure.** If Kubernetes evidence exists but contains no
  Deployment, a Deployment rule is *not applicable* (listed in `not_applicable_rules`), rather
  than a pass or a fail. Applicability is a different thing from coverage.

### One evidence item

```json
{
  "kind": "kubernetes",
  "path": "k8s/deployment.yaml",
  "line": 18,
  "excerpt": "- name: shop-api",
  "note": "shop-api: securityContext.capabilities.drop is not set"
}
```

`path` is relative to the assessed target, POSIX-style. `line` is 1-based and best effort: it is
`null` when the source cannot tell us (for example a minified JSON plan on one line). `excerpt`
is the source line, truncated to 160 characters. `note` (additive to the contract schema) says
in words what the engine observed at that location. The report's `evidence_inventory` lists
every file that was read with its `sha256` and the number of resources parsed from it, so a
reader can confirm which bytes a verdict was based on.

## 2. What counts as evidence

Six kinds. A directory target is walked recursively; only `.yaml`, `.yml`, `.json` files and
Dockerfile-named files are opened, and each is classified by **content**, not by directory name.

| Kind | Recognised by | Resources produced |
|---|---|---|
| `kubernetes` | YAML with string `apiVersion` + `kind` (multi-document, `kind: List` unwrapped) | one per object, `type` = its `kind` |
| `prometheus` | `kind: PrometheusRule` (CRD, normalised to `spec`) or a top-level `groups:` list whose groups have `rules` | one per rule file |
| `github_workflow` | mapping with `jobs:` that sits under `.github/workflows/` or has an `on:` key | one `Workflow`; `meta.triggers` |
| `terraform` | JSON from `terraform show -json` (`resource_changes`, falling back to `planned_values`) | one per resource change; `type` = Terraform type |
| `dockerfile` | `Dockerfile`, `Dockerfile.*`, `Containerfile`, `*.Dockerfile` | one `Dockerfile` with parsed instructions |
| `service` | `apiVersion: provingground.dev/v1`, `kind: Service` (the declared intent) | one resource of internal type `ServiceSpec` |

Notes that matter when you write rules:

- **`ServiceSpec` vs the Kubernetes `Service`.** A repo normally holds both the declared
  `service.yaml` and a Kubernetes `Service` object. They are different things, so the declared
  one has the internal type `ServiceSpec`; `SVC-*` rules select that, and a regression test
  carries a manifest set containing both.
- **Terraform plans are evidence of intent, not of reality.** Resources whose only action is
  `delete` are skipped unless a rule opts in with `include_deleted`. Values the provider only
  computes at apply time are recorded from `after_unknown` and make a rule answer
  `open_question` (section 5).
- **service.yaml is validated** (apiVersion, `tier` 0-3, `dataClassification` enum, recovery
  block, dependencies, SLO objectives strictly between 0 and 100, window format, `{window}`
  placeholder in SLI queries). When the file is passed explicitly and is invalid, the run fails
  with every problem listed by line. When it is merely found while walking a directory, the
  problems become `warnings` in the report and the file is not used.
- **`spec.errorBudgetPolicy`** is an engine-side extension to the service schema: an optional
  string, a path (relative to the assessed tree) to the written error-budget policy. `SVC-007`
  fails when it is unset, passes when the file exists, and answers `open_question` when the
  path is absolute, escapes the tree, or the file is not in the assessed tree (the policy may
  live elsewhere, and the engine does not guess).
- **Where the line numbers come from.** YAML is parsed with `yaml.compose_all`, so every node
  carries its source line; the converter records the line for each path in the document. JSON
  is parsed with `json.loads` for the data and, best effort, composed as YAML (JSON is a YAML
  subset) to recover lines. Compact single-line JSON therefore has `line: null` and a
  synthesised excerpt.

## 3. Confidence and scoring

Verdicts become numbers in exactly one module (`scoring.py`).

```
weight(severity)       critical 8 | high 5 | medium 3 | low 1
pillar score           100 * sum(weight of passes) / sum(weight of passes and fails)
                       null when the pillar has no answered findings
pillar coverage        answered / (answered + open_question), as a percentage
overall score          mean of non-null pillar scores, weighted by pillar, renormalised
overall coverage       answered / (answered + open_question) across all findings
grade                  A >= 90, B >= 80, C >= 70, D >= 60, otherwise F
                       N/A when overall coverage < 60 or nothing was answered
```

Pillar weights: reliability 0.25, security 0.25, operational excellence 0.20, performance 0.15,
cost 0.15. They are fixed constants so that adding ten Kubernetes security rules does not
silently re-grade every service. The contract says "weighted mean" without fixing the weights;
these are this implementation's choice and are visible in `scoring.py`.

**Open questions are neither passes nor failures.** They lower coverage, and low coverage
suppresses the grade. Run the engine on a directory that holds only a Dockerfile and you get a
numeric score with grade `N/A` and coverage near 8%, not a letter. A score is only as
trustworthy as the share of questions that could be answered, so the two are always reported
together.

A worked check lives in `tests/test_engine_scoring.py`: hand-computed expectations (overall
48.7, security 68.8, ...) against a small fixed set of findings, so the formulas cannot drift
without a test noticing.

## 4. The rule DSL

A rule is either **declarative** (YAML below) or **Python-backed** (`python: <name>`) when it has
to reason across resources, such as "is this Deployment selected by *some* PodDisruptionBudget".
Python checks are a fixed in-repo registry. A user rules directory (`--rules DIR`) can add
declarative rules and reference built-in checks by name; it can never cause code to be imported
or run. Rule files are read with `yaml.safe_load` and validated at load time (unknown keys,
bad operators, invalid regexes, duplicate ids, `$service` use without `requires: [service]`
all raise `RuleError` with the file and rule id).

### Skeleton

```yaml
- id: K8S-SEC-003              # PREFIX-NNN, unique
  title: ...
  pillar: security             # operational_excellence|reliability|security|performance|cost
  severity: high               # critical|high|medium|low
  rationale: ...               # why this matters
  remediation: ...             # what to change
  references: [https://...]    # public docs only
  requires: [kubernetes]       # evidence kinds; any missing => one open_question
  question: ...                # what to ask for when evidence is missing
  select: {kind: "@workloads"} # which resources the rule looks at
  when: <predicate>            # optional gate; false => not applicable
  for_each: ["$pod.containers[*]"]   # optional: evaluate `check` once per subject
  where: <predicate>           # optional: drop subjects where this is not true
  check: <predicate>           # the verdict
  redact: true                 # optional: mask values in excerpts (secret-adjacent rules)
```

### Select

`kind` and `type` are interchangeable names for the resource type (`Deployment`,
`azurerm_storage_account`, `Workflow`, `ServiceSpec`, ...); either takes a string or list.
`type_matches` is a regex. Two groups expand to lists: `@workloads` (Pod, Deployment, StatefulSet,
DaemonSet, ReplicaSet, ReplicationController, Job, CronJob) and `@long_running` (Deployment, StatefulSet,
DaemonSet).

### Predicates

```
predicate := {all: [p, ...]} | {any: [p, ...]} | {not: p}
           | {path: <expr>, <op>: <value>, quantifier: all|any, default: <value>}
ops       := equals exists absent gte lte gt lt in matches contains has_keys
```

| Op | True when the value at `path` ... |
|---|---|
| `exists: true/false` | is present and not null / is missing or null |
| `absent: true/false` | the inverse of `exists` |
| `equals` | equals the operand; strict, so `true` does not equal `1` and `"1"` does not equal `1` |
| `gte lte gt lt` | compares numbers only (booleans are not numbers) |
| `in` | strictly equals one of the listed values |
| `matches` | is a string of at most 4096 characters and the regex `search`es it |
| `contains` | a list has the element, a string has the substring, a mapping has the key |
| `has_keys` | is a mapping containing every listed key |

Every op except `exists`/`absent` is false when the value is missing, so `{not: {path: x,
equals: false}}` passes for a field that was never set. That is deliberate: it lets a rule say
"must not be explicitly insecure" separately from "must be explicitly secure".

`quantifier` decides how a path with wildcards combines its matches: `all` (default) or `any`.
`default` supplies a value when the path is missing, for fields whose absence has a documented
meaning (it is noted in the evidence as "default ... assumed"). It is not applied when
Terraform says the value is unknown.

### Paths

Dotted keys with `[*]` / `*` wildcards and `[n]` indexes, plus bracketed quoted keys for names
containing dots: `spec.template.metadata.annotations["a.b/c"]`. A leading root selects the base:

| Root | Base object |
|---|---|
| (none) | the current subject (the `for_each` element, else the resource data) |
| `$pod` | the pod spec of a workload (works for Deployment, CronJob, Pod, ...) |
| `$podmeta` | the pod template metadata |
| `$meta` | engine metadata (Terraform `actions`, `references`; workflow `triggers`) |
| `$service` | the declared `service.yaml`; rules using it must list `service` in `requires` |
| `$root` | the resource's full data, ignoring `for_each` |

### Evaluation, step by step

1. `requires` check; any missing kind returns the single open question.
2. For each resource whose type matches `select` (and is not a deleted Terraform resource):
3. Evaluate `when`: false means this resource is skipped; unknown means open question.
4. If `for_each` is set, collect subjects, drop those failing `where`; no subjects means the
   resource is skipped (the rule is not applicable, not passing).
5. Evaluate `check` per subject. Any false makes the resource a `fail` (up to 10 evidence
   items); otherwise any unknown makes it an `open_question`; otherwise `pass` (up to 3
   items).

Predicates are three-valued (true, false, unknown). `all` is false if anything is false, else
unknown if anything is unknown. `any` is true if anything is true. `not` of unknown stays
unknown. Unknown arises only from Terraform values marked in `after_unknown`.

Findings are emitted per resource and sorted by `(rule_id, resource, status)`, which with no
clock makes `report.json` byte-identical for identical inputs (`--deterministic`, the default;
`--no-deterministic` stamps `generated_at`).

## 5. Worked examples

### A. Declarative, per-container: drop all capabilities

```yaml
select: {kind: "@workloads"}
for_each: ["$pod.containers[*]", "$pod.initContainers[*]"]
check: {path: securityContext.capabilities.drop, contains: ALL}
```

Each container (and init container) is a subject. Against `examples/shop-api/before` the
container has no `securityContext.capabilities`, so `contains` is false and the engine emits a
`fail` for `Deployment/shop-api` with evidence `k8s/deployment.yaml:18` and the note
"securityContext.capabilities.drop is not set". Against the `after` example the list holds
`ALL`, the evidence is the `drop` line, and the status is `pass`.

### B. Cross-resource, Python-backed: PodDisruptionBudget coverage

`K8S-REL-002` cannot be written as a per-resource predicate because the proof lives on a
*different object*. The registered check `pdb_coverage` takes each Deployment or StatefulSet
with an effective replica count of 2 or more, finds a `PodDisruptionBudget` in the same
namespace whose `spec.selector` matches the pod template labels, and cites the PDB's selector
as evidence on a pass or the workload's `spec` on a fail ("no PodDisruptionBudget in namespace
X selects pod labels {...}"). A single replica is skipped, since a PDB cannot protect it and
`K8S-REL-001` already reports it.

`OBS-006` (alerts damp flapping) is Python-backed for a different reason: it has a principled
exemption that is easier to get right and bound in code. Multiwindow multi-burn-rate alerts
deliberately omit `for:` because their short window already damps flapping (SRE Workbook,
chapter 5), so `alert_flap_guard` passes an alert that has no `for:` only when its `expr` joins,
with `and`, two *different* windows of one recording-rule family (`...ratio_rate1h` and
`...ratio_rate5m`). Same window twice, `or`, unrelated families and raw `rate(x[5m])` selectors do
not qualify, and plain threshold alerts still need `for:`. The detector tokenises by hand instead
of using a backtracking regex, because alert expressions are untrusted input.

### C. Unknown at plan time becomes a question, not a verdict

`TF-SEC-001` is `select: {type: azurerm_storage_account}` with
`check: {path: min_tls_version, in: [TLS1_2, TLS1_3]}`. If the plan has
`after_unknown.min_tls_version: true` (the value is computed during apply), the leaf is
*unknown*, the resource outcome is `open_question`, and the question asks for post-apply state or
a value pinned in configuration. The test `test_unknown_terraform_value_is_an_open_question`
covers it. This is the clearest case of the principle: the plan neither proves nor disproves the
control, so the report says so.

## 6. Treating input as hostile

The files being assessed are untrusted data, including their comments and text.

- **Parsing.** Only `yaml.compose_all` plus a scalar-only `SafeConstructor` is used, so no
  Python object tags can be constructed; there is no `yaml.load` anywhere. JSON uses
  `json.loads`. Mapping keys are always strings, so `on:` in a workflow stays `"on"`.
- **Limits** (all in `util.py`): 2 MiB per file, 200 documents per file, nesting depth 64,
  200,000 nodes per file (which bounds alias "billion laughs" expansion), 5,000 files per run,
  4,096 characters for any string a regex is applied to. Exceeding a limit produces a warning
  (directory target) or an error (single explicit file), never a hang.
- **Paths.** Directory walks use `followlinks=False`; files that are symlinks pointing outside
  the target are skipped with a warning; `.git`, `node_modules`, `.terraform`, virtualenvs
  and caches are not entered.
- **No execution.** No network, no `eval`, no `shell=True`, no subprocess in the engine.
- **Text is never an instruction.** Comments, README text and annotations are not interpreted.
  `tests/fixtures/engine/injection/` holds a tree full of hostile text addressed to an
  automated assistant, and `test_engine_injection.py` asserts that scores and verdicts are
  identical with and without it. There is exactly one intentional exception, stated here
  rather than hidden: a Dockerfile comment of the form `# HEALTHCHECK: <where health is
  checked>` can satisfy `IMG-005` (low severity), because under Kubernetes the probes replace
  the Docker HEALTHCHECK and the comment is the only place to say so. Its text is not parsed
  beyond "something follows the colon".
- **Output.** Every untrusted string rendered into HTML is escaped; the scorecard has a CSP
  meta tag with sha256 hashes for its single inline `<style>` and `<script>`, no inline `style`
  attributes, no external requests, and a script that only filters and sorts existing rows
  (it never assigns `innerHTML`). CSV cells that
  begin with `=`, `+`, `-`, `@` are prefixed with `'` against spreadsheet formula injection,
  and Markdown cells are escaped. SARIF locations are relative URIs with `..` segments dropped.
- **Secrets.** Rules that touch secret-adjacent fields set `redact: true`, which masks the value
  in the excerpt and keeps the name.

## 7. Report schema additions

`report.json` is `pgctl.report/v1`. Keys added on top of the contract, all additive so consumers
of the contract shape keep working: top-level `tool` (`name`, `version`), `not_applicable_rules`
(rule ids that matched nothing), `warnings` (parse problems, skipped files, schema complaints),
`summary.not_applicable`, `summary.rules_total`, and the optional evidence `note`. The diff
result gains `no_longer_evaluated` and `resource_detail` (section 8).

## 8. Comparing two reports

`pgctl diff before.json after.json` (and `pgctl.api.diff_reports`) compares **rules**, not
(rule, resource) pairs. Resources get renamed between revisions (a workflow `build` becomes
`ci`), and a (rule, resource) key would report the same unfixed rule as both gone and new.
Each rule is judged on the set of statuses it has across all of its resources:

| Bucket | Meaning |
|---|---|
| `fixed` | failed somewhere before, passes on every resource after |
| `still_failing` | fails somewhere both before and after, even on different resources |
| `regressed` | had passes and no failures before, fails somewhere after |
| `new_fail` | fails after; was not evaluated (or only an open question) before |
| `new_open` / `resolved_open` | an open question appeared / disappeared for that rule |
| `no_longer_evaluated` | failed before and now yields no finding (not claimed as fixed) |

`resource_detail` keeps the per-resource before/after statuses behind these lists, for anyone
who needs to know *which* resource changed. `--fail-on-regression` exits 1 on `regressed` or
`new_fail`. The buckets `fixed`, `still_failing`, `regressed` and `new_fail` are disjoint.

## 9. Maintenance

- Regenerate the catalogue after changing any rule: `pgctl rules list --format md >
  docs/rules.md`. A test asserts the committed file equals the generated output.
- Add a declarative rule by appending to one of `src/pgctl/rules/*.yaml`; the per-rule test
  table in `tests/test_engine_rules.py` requires a passing case on the gold fixture and a
  surgical mutation that fails, so a rule that cannot fail cannot be merged.
- Reference links in rules point at public documentation and are not continuously
  link-checked. A sample of the less certain ones (12 of 66) was opened with a fetch tool during
  development; several GitHub Docs pages have since moved and redirect. Treat a dead link as a
  bug in the rule, not in the engine.

## 10. What this does not verify

Stated so nobody over-reads a green scorecard:

- Evidence is **declared configuration**, not observed runtime. A passing rule means the
  manifest says so, not that the cluster does. Closing that gap is what the attack and measure
  steps of the loop are for.
- The Terraform loader follows the documented `terraform show -json` format; it has not been run
  against output from a real `terraform` binary in this sandbox. Likewise the Kubernetes rules
  have not been cross-checked with `kubectl` or `kubeconform`, and SARIF output has not been
  ingested by GitHub code scanning. The tests validate structure and invariants only.
- Rules are opinionated checks of common failure modes. They are not a compliance mapping.
