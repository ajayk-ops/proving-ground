# sre-agent-kit

Claude Code plugin from the [Proving Ground](https://github.com/ajayk-ops/proving-ground) project:
agents, skills and enforced guardrails for evidence-grounded resilience engineering.

```
/plugin marketplace add ajayk-ops/proving-ground
/plugin install sre-agent-kit@proving-ground
```

**Subagents** `evidence-verifier` (read-only, tries to refute findings), `sre-architect`,
`security-auditor`, `chaos-engineer` (writes specs, has no shell), `postmortem-writer`, `rule-author`,
`red-team`. **Skills** `waf-assess`, `slo-design`, `chaos-gameday`, `blameless-postmortem`,
`threat-model`, `resilience-gate`, `redundancy-advisor`; each is also a `/sre-agent-kit:<name>`-style
entry point, and the commands `/assess /gameday /postmortem /threat-model /gate` wrap them.

**Guard hooks** (always on while the plugin is enabled): a Bash policy (blocks `terraform apply/destroy`,
recursive `rm`, non-`kind-*` cluster mutations, cloud CLIs, `curl | sh`, force pushes, env dumps), a file
policy (resolved-path confinement to the project, no credential files, no credential-shaped content,
no edits to hook/settings files) and a prompt secret scan. They fail closed. They are tripwires, not a
sandbox: pair them with Claude Code's sandbox and permission rules.

**Requirements:** Python 3 on `PATH` (the hooks), and for the skills the `pgctl` CLI from the
Proving Ground repository (`pip install proving-ground`). Not shipped here: the repository's SessionStart
and formatter hooks and the MCP server (`pip install 'proving-ground[mcp]'`, see the repository's
`.mcp.json`). This directory is generated from the repository's `.claude/` layer by `plugins/sync.py`;
do not edit the copies.
