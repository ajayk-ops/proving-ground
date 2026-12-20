# Proving Ground developer entry points. Run `make help`.
# Targets that call `pgctl` need the package installed (`make setup`).

PYTHON     ?= python3
PGCTL      ?= pgctl
PIP_FLAGS  ?=
OUT        ?= out
EXAMPLES   := examples/shop-api
RUNBOOK_BASE ?= https://github.com/example-corp/shop-api/blob/main
# The gate used by the demo: fail on any high/critical finding or a score under 70, but only trust a
# grade when at least 60% of rules could be answered with evidence.
GATE_ARGS  ?= --fail-on high --fail-under 70 --min-coverage 60
YAMLLINT_CONFIG := $(wildcard .yamllint.yaml)

.DEFAULT_GOAL := help
.PHONY: help setup test lint fmt assess-before assess-after gate-demo slo-gen report e2e teardown clean

help: ## List targets
	@awk -F':.*## ' '/^[a-z0-9-]+:.*## / {printf "  %-14s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

setup: ## Install pgctl (editable) with dev tools
	$(PYTHON) -m pip install $(PIP_FLAGS) -e ".[dev]"

test: ## Unit tests: pgctl, shop-api app, and the infra scripts
	$(PYTHON) -m pytest
	$(PYTHON) -m pytest apps/shop-api/tests
	$(PYTHON) -m pytest scripts/tests

lint: ## ruff, yamllint (if configured), shell syntax; shellcheck when installed
	ruff check .
	ruff format --check .
	yamllint $(if $(YAMLLINT_CONFIG),-c $(YAMLLINT_CONFIG),-d relaxed) $(EXAMPLES) infra
	@for f in scripts/*.sh; do bash -n "$$f" || exit 1; done
	@if command -v shellcheck >/dev/null 2>&1; then shellcheck scripts/*.sh; else echo "shellcheck not installed: skipped (bash -n only)"; fi

fmt: ## Apply ruff formatting and autofixes
	ruff format .
	ruff check --fix .

# EXPECTED TO FAIL THE GATE. `before` is deliberately sloppy, so pgctl exits 1 here. This target inverts that:
# it succeeds when the gate fails (exit 1) and fails if the gate unexpectedly passes (0) or errors (2+).
# That is what lets `gate-demo` run before -> after -> diff without make aborting on the first red result.
assess-before: ## Assess the sloppy `before` example (the gate is expected to FAIL)
	@mkdir -p $(OUT)/before
	@$(PGCTL) assess $(EXAMPLES)/before --service $(EXAMPLES)/before/service.yaml --out $(OUT)/before $(GATE_ARGS); rc=$$?; \
	if [ $$rc -eq 1 ]; then echo "OK: gate FAILED for 'before', as intended (exit 1)"; \
	elif [ $$rc -eq 0 ]; then echo "ERROR: 'before' unexpectedly PASSED the gate"; exit 1; \
	else echo "ERROR: pgctl failed with exit $$rc (usage or input error, not a gate result)"; exit $$rc; fi

assess-after: ## Assess the hardened `after` example (the gate is expected to PASS)
	@mkdir -p $(OUT)/after
	$(PGCTL) assess $(EXAMPLES)/after --service $(EXAMPLES)/after/service.yaml --out $(OUT)/after $(GATE_ARGS)

gate-demo: assess-before assess-after ## before (fails) -> after (passes) -> diff of the two reports
	$(PGCTL) diff $(OUT)/before/report.json $(OUT)/after/report.json

slo-gen: ## Regenerate burn-rate rules from after/service.yaml into out/ and diff against the shipped file
	@mkdir -p $(OUT)
	$(PGCTL) slo gen $(EXAMPLES)/after/service.yaml --runbook-base-url $(RUNBOOK_BASE) --out $(OUT)/slo-rules.yaml
	@diff -u -I '^#' $(EXAMPLES)/after/prometheus/rules.yaml $(OUT)/slo-rules.yaml >/dev/null \
	  && echo "generated rules are identical to after/prometheus/rules.yaml" \
	  || { echo "generated rules DIFFER from after/prometheus/rules.yaml:"; diff -u -I '^#' $(EXAMPLES)/after/prometheus/rules.yaml $(OUT)/slo-rules.yaml; exit 1; }

report: assess-after ## Write out/ including the HTML scorecard (out/scorecard.html)
	$(PGCTL) report $(OUT)/after/report.json --html $(OUT)/scorecard.html

e2e: ## kind: create cluster, deploy `after`, run one chaos experiment (needs docker, kind, kubectl, helm)
	scripts/demo-kind.sh
	scripts/gameday.sh pod-kill --out $(OUT)/gameday/pod-kill.json
	@echo "result: $(OUT)/gameday/pod-kill.json"

teardown: ## Delete the kind cluster created by `make e2e`
	scripts/teardown.sh

clean: ## Remove generated output and caches
	rm -rf $(OUT) .pytest_cache .ruff_cache htmlcov .coverage
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
