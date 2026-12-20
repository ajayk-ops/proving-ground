---
name: threat-model
description: "Build a threat model for a service or for this repo's own agent layer using STRIDE plus agentic threats (prompt injection via scanned content, excessive agency, tool abuse, data exfiltration, supply chain of skills/MCP). Produces a data-flow description, a threat table with mitigations and test references, and residual risk. Use for design reviews, new features that add tools/hooks/MCP servers, or security sign-off prep."
when_to_use: "Triggers include \"threat model\", \"STRIDE\", \"attack surface\", \"is it safe to give the agent...\", \"what could go wrong with this MCP tool\"."
argument-hint: "<service-or-component>"
allowed-tools: Read Grep Glob Write Edit Bash(pgctl *)
---

# Threat modelling (STRIDE + agentic)

Output is a living document: `docs/security/threat-model.md` (or the path given). Be specific and testable.

## Steps
1. **Scope and assets.** What are we protecting (data, availability, integrity of decisions, credentials,
   the pipeline itself)? Who are the actors (user, CI, agent, attacker with repo write, attacker with only
   influence over scanned content)?
2. **Data-flow description** (text or Mermaid): processes, data stores, trust boundaries, and every place
   *untrusted text enters a decision*. Mark each boundary. Use
   [references/dfd-prompts.md](references/dfd-prompts.md) to avoid missing flows.
3. **STRIDE per element and per boundary crossing.** Use the table in
   [references/stride-agentic.md](references/stride-agentic.md). Each threat gets an ID, a one-sentence
   attack, and a rating (likelihood x impact, with the reasoning).
4. **Agentic threats**: walk the catalog in the same reference (injection, confused deputy, excessive
   agency, tool-argument injection, secret exfiltration, memory/skill poisoning, supply chain).
5. **Mitigations that exist**: cite the file (`path:line`) or test that enforces it. A mitigation that
   is only a prompt instruction is rated *weak* and listed as such: prompts suggest, hooks and
   permissions enforce, and a deterministic core removes the decision from the model entirely.
6. **Gaps and residual risk**: what is not mitigated, who owns it, review date.
7. **Verification plan**: which threats have an automated test (`tests/test_injection*`, `tests/test_hooks*`,
   `tests/test_mcp*`), which need a manual exercise (hand to `red-team`).

## Rules
- Threat model the *design as built*, citing code, not the design as hoped.
- No real-world attack details beyond what is needed to define the mitigation; no exploit code.
- Every "accepted" risk has an owner and an expiry date.
- Do not mark a threat mitigated because a document says so; require a test or enforcement point.
