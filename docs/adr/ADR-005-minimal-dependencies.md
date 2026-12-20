# ADR-005: Minimal dependencies (standard library plus PyYAML) as a supply-chain control

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [ADR-003](ADR-003-yaml-rule-dsl.md), [docs/security/](../security/), [pyproject.toml](../../pyproject.toml)

## Context and problem statement

`pgctl` reads files it does not control, often inside CI with a token in the environment. Every runtime dependency is code that executes with that token's privileges and a transitive tree that can change under us. Recent history of package ecosystems (typosquatting, maintainer account takeover, malicious updates) makes this a first-order risk for a tool whose whole pitch is *security-minded engineering*.

The usual Python CLI stack (a CLI framework, a validation library, a terminal-formatting library, a templating engine, a YAML library with round-tripping) is comfortable and typically adds dozens of transitive packages.

**How much of that comfort is worth its supply-chain cost for a tool of this size?**

## Decision drivers

- Smallest feasible attack surface and audit surface.
- A reviewer can read the full dependency list in one glance.
- Installation works offline from a wheel cache and in minimal CI images.
- No loss of defensive parsing quality on untrusted YAML.

## Considered options

### Option 1: Conventional rich stack

For example Typer or Click, Pydantic, Rich, Jinja2, `ruamel.yaml`, `jsonschema`.

- Good: less code to write, better terminal UX, richer validation, round-trip YAML with comments.
- Bad: tens of packages to track and audit; faster-moving APIs; Jinja2 and friends are powerful and so are an attack surface of their own; harder to reason about what executes during `pgctl assess`.

### Option 2: Standard library plus PyYAML (chosen)

`argparse`, `dataclasses`, `json`, `csv`, `html.escape`, `hashlib`, `pathlib`, plus PyYAML for parsing. The MCP server depends on the `mcp` SDK, but only as an **optional extra** (`pip install "proving-ground[mcp]"`), so the core install never pulls it.

- Good: one direct runtime dependency, and PyYAML itself has no runtime dependencies of its own. The whole supply chain is reviewable in minutes.
- Good: parsing untrusted YAML uses `yaml.safe_load` / `safe_load_all` only. Line tracking is done by subclassing `SafeLoader`, which keeps the safe constructor set.
- Bad: more code is ours. Input validation is explicit code rather than declarative models; terminal output is plain text; HTML reports are generated with `html.escape` and f-strings instead of an auto-escaping template engine, so escaping discipline is on us. Every interpolated value must go through `html.escape`, and a test that feeds markup-bearing input through the report renderer is the control.
- Bad: PyYAML is a YAML 1.1 parser with well-known surprises (`yes`/`no`/`on`/`off` as booleans, sexagesimal numbers). Evidence loaders must not assume string types for unquoted scalars.

### Option 3: Standard library only

Write a YAML subset parser.

- Good: zero third-party code.
- Bad: a hand-rolled YAML parser is the worst possible security trade: it is exactly the kind of component where subtle bugs become vulnerabilities, and manifests in the wild use anchors, multi-document streams, block scalars and flow styles. Rejected firmly: the reviewed library is safer than our own parser.

## Decision outcome

Chosen: **Option 2.** `pyproject.toml` lists `pyyaml>=6.0` as the only runtime dependency. Development tooling (pytest, pytest-cov, ruff, yamllint, pip-audit, cyclonedx-bom) lives in the `dev` extra and never ships to users.

### Consequences

- **Good:** A short, auditable dependency story: `pip-audit` on a tiny tree produces few findings and little noise, and an SBOM from `cyclonedx-bom` is small enough to read.
- **Good:** Fewer breaking upgrades; Dependabot pull requests are rare and easy to review.
- **Bad:** Developer ergonomics. Sub-command wiring through `argparse` is more verbose than a decorator-based framework, and error messages must be written by hand.
- **Bad:** The constraint needs ongoing discipline. "Just one small library" is how supply chains grow. The rule is: a new runtime dependency requires an ADR amendment that names the alternatives and the attack surface it adds.
- **Neutral:** The same reasoning applies to GitHub Actions used in workflows: prefer few, pin by commit SHA. The workflow decisions belong to the security documentation, not here.

## Validation

- A reviewer can verify the claim in one command: `pip install .` then `pip list` in a clean environment shows the package, PyYAML and installer tooling only.
- Ruff's `S` (bandit) rules are enabled for the repository, so `eval`, `shell=True`, unsafe `yaml.load` and similar patterns fail linting.
