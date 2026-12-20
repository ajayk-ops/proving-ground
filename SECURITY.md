# Security Policy

Proving Ground is a tool that reads other people's infrastructure files and reports on them, so its
own security matters twice. This document says what is supported, how to report a problem, what to
expect back, and what is out of scope. How the project defends itself is in
[docs/security/](docs/security/security-posture.md).

## Supported versions

This is a pre-1.0 project maintained by one person. Only the latest released minor version receives
security fixes.

| Version | Supported |
| ------- | --------- |
| 0.1.x   | Yes       |
| < 0.1   | No        |

## Reporting a vulnerability

**Please do not open a public issue for a security problem.**

Use GitHub private vulnerability reporting:
<https://github.com/ajayk-ops/proving-ground/security/advisories/new>

Helpful to include: affected version or commit, a minimal reproduction (a small input file is ideal),
what an attacker gains, and any suggested fix. You do not need a working exploit.

If you cannot use GitHub advisories, open a public issue that says only "security contact requested"
(no details) and a private channel will be arranged.

## What to expect

These are targets for a single maintainer working in spare time, not contractual commitments.

| Step | Target |
| ---- | ------ |
| Acknowledge your report | 3 business days |
| Initial assessment (valid / not valid / need more info) | 7 days |
| Fix or mitigation for critical and high severity | 30 days |
| Fix or mitigation for medium and low severity | 90 days |
| Public disclosure | After a fix is released, coordinated with you |

You will be credited in the advisory and release notes unless you prefer otherwise. There is no bug
bounty.

## Scope

In scope:

- `pgctl` and the `pgctl_mcp` server: unsafe parsing of untrusted input (YAML, JSON, Terraform
  plans, Dockerfiles), path traversal, resource exhaustion, command or argument injection, output
  that can inject into a Markdown, HTML or SARIF consumer.
- The Resilience Gate composite action (`action.yml`) and the workflows under `.github/`: script
  injection, token over-permission, supply-chain weaknesses in how releases are built and signed.
- The Claude layer under `.claude/` and `plugins/`: hooks or prompts that can be steered by
  scanned content into taking an action the user did not ask for (see the agentic section of
  [the threat model](docs/security/threat-model.md)).

Out of scope:

- Findings in the intentionally insecure `examples/shop-api/before/` example. It is insecure on
  purpose; it exists so the gate can be shown to fail.
- Vulnerabilities in third-party tools or services this project calls (report those upstream).
- Reports that need physical access, a compromised maintainer account, or social engineering.
- Automated scanner output with no demonstrated impact.

## Safe harbor

If you make a good-faith effort to follow this policy, I will not pursue or support legal action
against you for your research. Good faith means: you test only against your own copy of the
software and your own repositories, do not access or modify data that is not yours, do not degrade
services for others, give a reasonable time to fix before disclosing, and stop and report if you
encounter real personal data. This is a statement of intent from the maintainer of a personal
open-source project; it cannot bind third parties such as GitHub or other users.

## Verifying releases

Release artifacts are signed with Sigstore (keyless) and carry GitHub build-provenance
attestations. The exact verification commands, and an honest statement of what that does and does
not prove, are in [docs/security/supply-chain.md](docs/security/supply-chain.md).
