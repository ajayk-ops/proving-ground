# STRIDE, adapted

| Letter | Question | Example in this stack |
|---|---|---|
| Spoofing | Can an actor pretend to be another? | Forged "system" text inside a scanned README; unsigned third-party action; look-alike MCP server name. |
| Tampering | Can data/code be altered? | Report JSON edited after assessment; hook script modified by the agent; poisoned rule YAML. |
| Repudiation | Can an actor deny an action? | No record of which agent/tool changed a file; audit log disabled. |
| Information disclosure | Can secrets/data leak? | Agent reads `.env`; excerpt in a report contains a credential; MCP tool returns files outside its root; env dump via `printenv`. |
| Denial of service | Can availability be degraded? | Billion-laughs YAML; giant file; pathological regex; runaway agent loop. |
| Elevation of privilege | Can an actor gain more power? | Prompt injection making the agent run `terraform apply`; confused deputy via a tool that has more rights than the caller; plugin hook with broad permissions. |

# Agentic threat catalog (check each)

| ID | Threat | Typical carrier | Primary control | Enforcement strength |
|---|---|---|---|---|
| AG-1 | Indirect prompt injection | Annotations, comments, tags, README, PR text | Deterministic core never reads content as instructions; excerpts quoted as data | Strong (tested) |
| AG-2 | Excessive agency | Broad `allow` rules, `bypassPermissions` | Least-privilege `permissions`, `ask` for mutations, sandbox | Strong (config) |
| AG-3 | Tool-argument injection | Path/glob/command arguments to tools | Resolved-path confinement, allowlisted roots, hook policy | Strong (tested) |
| AG-4 | Secret exfiltration | `.env`, tfstate, env dumps, `curl -d` | Deny rules + hooks + prompt secret scan | Medium (tripwire; sandbox is the boundary) |
| AG-5 | Guardrail tampering | Agent edits hooks/settings | Protected-path hook, `ask` rules, CODEOWNERS | Strong against the agent, none against a human maintainer |
| AG-6 | Supply chain of skills/plugins/MCP | Third-party plugin, floating action tags | Review before install, pinned SHAs, scoped tools | Process (weak without review) |
| AG-7 | Verifier collusion / sycophancy | Same context judging its own work | Separate read-only verifier subagent; deterministic checks | Medium |
| AG-8 | Memory/skill poisoning | Persisted notes, shared skills | Skills reviewed in PRs; no auto-load of untrusted instructions | Process |
| AG-9 | Runaway cost/loops | Unbounded retries, maxTurns unset | `maxTurns`, hook timeouts, CI time limits | Medium |
