# ADR-006: Hooks as enforced guardrails, prompts as suggestions

- **Status:** Accepted
- **Date:** 2026-12-19
- **Deciders:** Project maintainer
- **Related:** [ADR-002](ADR-002-deterministic-core-llm-at-edges.md), [agentic-workflow.md](../agentic-workflow.md), [CLAUDE.md](../../CLAUDE.md)

## Context and problem statement

This repository is built and maintained with Claude Code. Any constraint that must always hold (no secrets written to disk, no edits to protected paths, no weakened rule without a test, no destructive command) needs a home. The tempting home is a sentence in `CLAUDE.md`: "never commit secrets". That sentence is *context*. A model usually follows it and sometimes does not, particularly under a long session, a conflicting instruction or a prompt injection hidden in a file it just read.

**What mechanism makes a rule true rather than likely?**

## Decision drivers

- Invariants must hold regardless of what the model "decides".
- Enforcement must be testable like any other code.
- The mechanism must not become a way to silently disable protection.
- Keep the friction low for legitimate work, or people will route around the controls.

## Considered options

### Option 1: Instructions only (`CLAUDE.md`, skills, system prompts)

- Good: zero engineering; expressive; handles judgment calls and style.
- Bad: advisory by nature. No enforcement, no audit trail, and the same text channel that carries the rule can carry an attack that argues against it.

### Option 2: Permission rules only (`.claude/settings.json` allow and deny lists)

- Good: enforced by the harness, not the model; simple to read.
- Bad: coarse. Pattern matching on tool names and command prefixes cannot express "do not write a string that looks like a credential", nor "this edit touches a rule file but no test file changed". Command patterns can also be sidestepped by composing a command differently, so they are a seat belt, not a vault.

### Option 3: Layered: instructions, permission rules, hooks, and CI as the backstop (chosen)

Hooks are scripts that the Claude Code harness runs at defined lifecycle points, for example before a tool call executes. A pre-tool-use hook can inspect the proposed call and deny it, and the denial reason is returned to the model so it can adapt. Because the script is ordinary code, it can implement arbitrary checks and be unit-tested.

Each layer gets the job it is good at:

| Concern | Mechanism | Why |
|---|---|---|
| Style, conventions, how to approach a task | `CLAUDE.md`, skills | Judgment and context; failure is cheap |
| Coarse capability limits (tools, commands, directories) | Permission rules in `settings.json` | Enforced by the harness; easy to audit |
| Invariants that must always hold | Hooks | Deterministic, testable, specific; fail with an explanation the model can act on |
| The final word | CI and branch protection | Cannot be bypassed from a developer machine, so it is the real control |

- Good: defense in depth; every always-true rule has a deterministic implementation and a test.
- Bad: more code to maintain, and hooks add latency to tool calls, so they must be fast.
- Bad: hooks and settings are code that runs with the user's privileges. A malicious change to `.claude/` is a real attack path.

### Option 4: Sandbox only

Run the agent in a container or VM with no credentials and no network.

- Good: strongest containment; protects against what we did not anticipate.
- Bad: does not express project rules (it cannot know a rule file needs a test); heavy for everyday work.
- Note: complementary, not alternative. For running an agent against an untrusted repository, a sandbox is the right *additional* layer.

## Decision outcome

Chosen: **Option 3.** The policy is stated as a rule: *anything that must always hold is a hook or a CI check, never only a sentence in `CLAUDE.md`.* The concrete hook set is in `.claude/hooks/` and described in [agentic-workflow.md](../agentic-workflow.md); this ADR fixes the principle, not the list.

### Consequences

- **Good:** The agent's behavior at the boundaries is predictable and testable. Hook logic has unit tests (`tests/test_hooks*.py`), so "the guardrail works" is a checked claim.
- **Good:** A blocked call comes with a reason, which turns many blocks into an immediate correction rather than a stall.
- **Bad: fail-open risk.** Per Claude Code's hook documentation at the time of writing, a *blocking* result is signaled by a specific exit code (2); other non-zero exits are treated as non-blocking errors and execution continues. A hook that crashes with an unhandled exception therefore fails *open*. Security hooks must catch their own exceptions and deny on internal error. Verify the current semantics in the official hooks documentation when changing any hook.
- **Bad:** Hooks can be disabled or edited by whoever controls the machine, so they are a convenience layer for the honest case. CI is what stops the dishonest or careless case.
- **Bad:** `.claude/**` is security-sensitive code. It needs review as rigorous as CI configuration, including code ownership rules.
- **Neutral:** Hook latency is paid on every tool call. Keep hooks to a single process start with no network.

## Validation

- `tests/test_hooks*.py` exercise each hook with allow and deny inputs, including malformed input, to confirm the fail-closed behaviour.
- `tests/test_injection*.py` check that text embedded in evidence does not alter engine output.
- CI runs the same lint, test and gate commands as a developer, so a bypassed local hook is caught at the pull request.
