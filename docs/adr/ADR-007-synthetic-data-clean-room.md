# ADR-007: Synthetic data and a clean-room policy

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [ADR-001](ADR-001-evidence-first-findings.md), [SECURITY.md](../../SECURITY.md), [CONTRIBUTING.md](../../CONTRIBUTING.md)

## Context and problem statement

A resilience tool is only convincing if its examples feel real: a service with dependencies, SLOs, a believable incident. The easiest way to make an example feel real is to copy the *shape* of a real system the author has worked on. That is also the easiest way to leak something that was never theirs to publish.

Anyone who has operated production systems for organizations whose information is confidential carries three kinds of risk into a public repository:

1. **Direct disclosure:** names, hostnames, account or subscription identifiers, ticket numbers, internal metric or service names, diagrams.
2. **Inference:** an architecture specific enough to identify its owner, or an incident narrative recognisable to those involved.
3. **Implied affiliation:** wording that suggests an organization endorsed, used or contributed to the project.

The cost of getting this wrong is lopsided: a hollow but safe example costs some realism; a leak can cost contracts, employment and trust.

**What policy keeps every example realistic enough to teach, and structurally incapable of disclosing anything real?**

## Decision drivers

- Zero real data, by construction rather than by careful redaction.
- Realism comes from public sources and general practice, not from private systems.
- Safe for others to fork, contribute to and cite.
- Verifiable by a reviewer without asking them to trust the author.

## Considered options

### Option 1: Sanitize real artifacts

Start from real manifests, dashboards and postmortems; scrub names and numbers.

- Good: highest apparent realism; least invention effort.
- Bad: sanitization is a one-way, error-prone process. Residual structure (naming conventions, topology, version quirks, timing patterns) re-identifies. History and metadata (git history, document properties, screenshots) leak what the text hides. A single miss is unrecoverable once public. Rejected.

### Option 2: Assess public third-party projects

Run the tool against well-known open-source sample applications and publish the results.

- Good: real code, public by definition; external validity.
- Bad: judging someone else's project in public carries social cost and can be unfair; their code changes under us; it does not give us control over *what failure to demonstrate*. Appropriate as an occasional, careful complement, not as the foundation.

### Option 3: Fully synthetic, clean-room examples (chosen)

All services, organizations, data and incidents are invented: one fictional service (`shop-api`), one fictional organization (`example-corp`), reserved names and ranges (`example.com` per RFC 2606; documentation addresses such as `203.0.113.0/24` per RFC 5737), and synthetic experiment results explicitly flagged `"synthetic": true`. Realism is sourced from **public documentation, published postmortem practice and general engineering knowledge** (for example vendor documentation and the Google SRE books), never from private systems.

- Good: nothing real exists to disclose; contributors and forks inherit the same safety; the example is shaped to teach (we choose the failure mode).
- Bad: some realism is lost. Synthetic incidents can feel tidy.

## Decision outcome

Chosen: **Option 3.** Rules for every contributor, human or agent:

1. **Invented names only.** Services, teams, orgs and people in examples are fictional. Teams appear as roles (`team-checkout`, `platform-team`). Sample postmortems contain no personal names.
2. **Reserved identifiers.** Use `example.com` and its subdomains, and `203.0.113.0/24` for addresses. No real hostnames, subscription IDs, tenant IDs or account numbers.
3. **No secrets, including fake ones that look real.** Anything shaped like a cloud access key or a token is indistinguishable from a leak to a scanner and to a reader, even when it is a placeholder. Describe the shape in prose instead.
4. **Synthetic labelling.** Generated or illustrative results carry `"synthetic": true`, and documents derived from them say so on the first line.
5. **No implied affiliation.** No employer, client, customer or vendor is named as a user or source, except public technologies cited for what they are.
6. **Knowledge, not artifacts.** Patterns and techniques are fair game. Copying a real document's structure, numbers or phrasing is not.

### Consequences

- **Good:** The repository is safe to publish, fork and discuss in public. A reviewer can confirm the policy by reading the examples.
- **Good:** Teaching quality improves: each example exists to demonstrate one idea cleanly, and the "after" example keeps a few honest gaps.
- **Bad:** Reduced realism and the occasional suspicion that a synthetic example is "toy". Mitigations: ground every rule and runbook in public documentation and cite it, and make the experiments genuinely runnable rather than slideware.
- **Bad (and subtle): a denylist cannot live in the repository.** The obvious control, a scan for a list of sensitive terms, fails when committed: the list itself would be the disclosure. Any such check must stay in an uncommitted local hook or private configuration. The committed controls are therefore generic: secret scanning, review, and this policy.
- **Bad:** Policy relies on discipline for things scanners cannot see, such as a narrative that is too specific. Reviewers should treat "too specific to be invented" as a smell.

## Validation

- Secret scanning is configured for CI and for pre-commit (`.gitleaks.toml`, `.pre-commit-config.yaml` at the repository root; see [SECURITY.md](../../SECURITY.md)).
- Reviewers can grep examples and docs for non-reserved domains and non-documentation IP ranges.
- Git history and file metadata are part of the disclosure surface (author identity, commit messages, document properties, screenshots). Treat them with the same care as file contents when publishing.
