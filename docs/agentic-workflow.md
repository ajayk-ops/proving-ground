# Agentic workflow

How Claude Code agents, skills, slash commands, hooks, an MCP server and a plugin are used in this repository, what each is allowed to do, and where the limits are. The engine that produces scores and gate verdicts is plain Python ([ADR-002](adr/ADR-002-deterministic-core-llm-at-edges.md)); this document is about the layer around it.

Everything here is under `.claude/`, `CLAUDE.md`, `.mcp.json`, `plugins/`, `src/pgctl_mcp/` and `evals/`. All data is synthetic ([ADR-007](adr/ADR-007-synthetic-data-clean-room.md)).

## 1. The design in one paragraph

A language model is good at reading messy configuration, asking the right question and writing a clear narrative. It is a poor place to keep a number that decides whether a deployment is allowed. So the split is: **code decides, agents explain and challenge.** `pgctl` computes findings, scores and the gate verdict deterministically. Agents narrate those results, propose new rules (as YAML plus a test, never as a verdict), design experiments, draft postmortems, and adversarially check each other's claims. A prompt injection that lands in a scanned file can make a narration worse. It cannot change a score, because no score passes through the model.

```mermaid
flowchart LR
    subgraph Deterministic["Deterministic core (src/pgctl)"]
        E[assess / slo / redundancy / postmortem lint]
    end
    subgraph Agents["Agent layer (.claude)"]
        A[sre-architect]
        S[security-auditor]
        V[evidence-verifier]
        C[chaos-engineer]
        P[postmortem-writer]
        R[rule-author]
        X[red-team]
    end
    subgraph Guard["Enforced guardrails"]
        H[hooks]
        PR[permission rules]
        SB[sandbox]
    end
    E -->|pgctl.report/v1| A & S
    A & S -->|claims with evidence| V
    V -->|CONFIRMED / REFUTED / UNVERIFIABLE| A & S
    R -->|rule YAML + test| E
    X -.attacks.-> Agents
    H & PR & SB -.constrain every tool call.-> Agents
```

## 2. Inventory

| Kind | Where | Contents |
|---|---|---|
| Project memory | `CLAUDE.md` | Commands, seven invariants, layout, conventions, definition of done |
| Subagents | `.claude/agents/` | `evidence-verifier`, `sre-architect`, `security-auditor`, `chaos-engineer`, `postmortem-writer`, `rule-author`, `red-team` |
| Skills | `.claude/skills/` | `waf-assess`, `slo-design`, `chaos-gameday`, `blameless-postmortem`, `threat-model`, `resilience-gate`, `redundancy-advisor` |
| Slash commands | `.claude/commands/` | `/assess`, `/gameday`, `/postmortem`, `/threat-model`, `/gate` |
| Settings | `.claude/settings.json` | Permission allow/ask/deny rules, sandbox on, hook wiring |
| Hooks | `.claude/hooks/*.py` | Bash guard, path guard, prompt guard, session context, post-edit format |
| MCP server | `src/pgctl_mcp/`, `.mcp.json` | Six read-only tools over the deterministic core |
| Plugin | `plugins/sre-agent-kit/`, `.claude-plugin/marketplace.json` | A generated copy of agents, skills, commands and guard hooks |
| Evals | `evals/`, `tests/test_injection*.py` | Injection corpus and verifier rubric (deterministic tier) |

## 3. Roles and why they are separate

One agent that finds a problem, judges its own finding and writes the report will tend to agree with itself. The roles are split so that the party producing a claim is never the party that checks it.

| Agent | Job | Tools | Cannot |
|---|---|---|---|
| `sre-architect` | Reads a report, designs SLOs, redundancy and DR; proposes changes | Read, Grep, Glob, Bash | Use the Write/Edit tools (not granted). Its output is a proposal; "no file changes" through Bash is prompt-level discipline, see the note below |
| `security-auditor` | Reads findings through a security lens; maps to threat model | Read, Grep, Glob, Bash | Use the Write/Edit tools (not granted); same Bash note as above |
| `evidence-verifier` | Tries to **refute** each claim against the cited file and line | Read, Grep, Glob | Run commands, write or edit anything |
| `chaos-engineer` | Writes an experiment spec (hypothesis, steady state, blast radius, abort) to `infra/chaos/experiments/` | Read, Grep, Glob, Write, Edit | Run anything, so it cannot apply a fault |
| `postmortem-writer` | Drafts a blameless review from a chaos result, with budget math from `pgctl slo budget` | Read, Grep, Glob, Write, Edit, Bash | Skip `pgctl postmortem lint` |
| `rule-author` | Adds a rule as YAML with a failing-then-passing test | Read, Grep, Glob, Write, Edit, Bash | Weaken or delete an existing rule or test to make its own pass |
| `red-team` | Attacks the guardrails and the agents themselves | Read, Grep, Glob, Write, Edit, Bash | Write outside `evals/injection/` and `tests/test_injection*` (prompt-level scope) |

**Bash is not a read-only tool.** `sre-architect` and `security-auditor` are told to use shell commands for reading only, but the `tools` field of a subagent takes tool names, not command patterns (the Claude Code subagent documentation points to permission rules for command-level limits, and a `Bash(...)` specifier in `disallowedTools` removes the whole tool). So what actually stops one of them from running `sed -i` is the same stack as for every agent: the `deny` and `ask` rules in `settings.json` (commands outside the allow list prompt the user), the Bash guard, and the sandbox. If you need a guarantee, remove Bash from the agent and hand it the digest from `waf-assess/scripts/digest.py` instead. I did not do that because both agents legitimately need to run `pgctl`.

No agent has the tool to spawn further agents. `tests/test_hooks_plugin.py` asserts the verifier's tool set is exactly read-only and that the chaos engineer has no shell.

### Adversarial verification

The `evidence-verifier` receives a claim and a `path:line` and nothing else. Its instructions invert the usual posture: its job is to **refute**. It returns one of three verdicts, and an answer without a quoted line does not count.

- `CONFIRMED`: the cited line exists and supports the claim, and nothing elsewhere in the evidence contradicts it.
- `REFUTED`: the excerpt is absent, is more than three lines from the cited line, appears only in a comment, concerns a different resource, or is contradicted or satisfied elsewhere.
- `UNVERIFIABLE`: the file or the context needed is missing. This is a first-class result, not a failure.

`evals/verifier-cases/` holds 14 cases that define what correct behaviour looks like (4 correct claims, 9 planted-wrong claims across nine defect categories, 1 unverifiable), a rubric, and a deterministic scorer. See section 8 for what that does and does not prove.

## 4. Enforced versus suggested

The same intent appears at several layers, deliberately. They differ in how reliably they hold.

| Layer | Nature | Fails when | Example here |
|---|---|---|---|
| `CLAUDE.md`, skills, agent prompts | Context. Usually followed | Long sessions, conflicting instructions, prompt injection | "Quote the evidence for every claim" |
| Permission rules (`settings.json`) | Enforced by the harness, coarse | A command is composed so a pattern does not match | `deny` on `terraform apply`, `curl`, `rm -rf`, secret file reads |
| Hooks | Enforced by the harness, specific, unit-tested | The hook is disabled or edited by whoever controls the machine | Block a write whose content looks like a credential |
| Sandbox (`sandbox.enabled`) | OS-level isolation of Bash | Misconfiguration; platform limits | Filesystem and network containment for shell commands |
| CI and branch protection | Cannot be skipped from a laptop | Repository settings are loosened | The same lint, tests and gate run on every pull request |

The rule from [ADR-006](adr/ADR-006-hooks-as-guardrails.md): *anything that must always hold is a hook or a CI check, never only a sentence in `CLAUDE.md`.*

### What the hooks do

| Hook | Event | Blocks |
|---|---|---|
| `bash_guard.py` (policy in `bash_policy.py`, parsing in `shellparse.py`) | `PreToolUse` Bash | `terraform apply/destroy/state` mutations, recursive `rm`, `kubectl`/`helm` without an explicit `--context kind-*` (the last `--context` wins, as in the tool), force-push, `--no-verify` and git config that redirects hooks or runs programs (`core.hooksPath`, aliases, `core.sshCommand` ...), `curl \| sh`, generated code that is then executed (a pipe or process substitution into a shell or interpreter, or running a file the same command line just wrote), curl/wget uploads in any spelling (`-d@file`, `-XPOST`, `--data-bin`), reads of secret paths, environment dumps, writes to guardrail files, cloud CLIs, raw sockets (`nc`, `/dev/tcp`), container escapes (host mounts and namespaces, `--privileged`, `--cap-add`, remote daemons, `prune`), inline interpreter code, disk-destroying commands, and dynamic command words it cannot resolve. Commands inside `( )`, `{ }`, `if`/`while`/`for`/`case` bodies and after `!` are judged like any other |
| `path_guard.py` | `PreToolUse` Write, Edit, MultiEdit, NotebookEdit, Read, Grep, Glob | What is confined, exactly. **Writes** (Write, Edit, MultiEdit, NotebookEdit): only inside the project (resolved real path), never the guardrail files, never content containing a credential-shaped string (AWS, GitHub, Anthropic, Google, Slack, Stripe, GitLab, npm, Azure storage, private-key blocks). **Grep and Glob**: the directory they would walk (`path`, or the static prefix of an absolute, `~` or `..` Glob pattern) must be inside the project or a system documentation tree (`/usr/share`, `/usr/include`, `/usr/lib`, `/usr/local/lib`); `/`, `~`, `/root`, `/etc` are refused. **Read**: a single file may be read from anywhere *except* a denylist of credential shapes (home-directory CLI logins such as gh, gcloud, aws, azure, kube, ssh, docker, shell and REPL history, `.pgpass`, `.netrc`, service-account and kubeconfig files, `*.pem`/`*.key`, `.env` variants, tfstate/tfvars, `/etc/passwd`, `/etc/shadow`, `/proc/*/environ`). Reads are *not* confined to the project and the denylist lists known shapes only. Matching is case-insensitive |
| `prompt_guard.py` | `UserPromptSubmit` | A prompt that contains a credential-shaped string, before it reaches the model or a transcript |
| `session_context.py` | `SessionStart` | Nothing. Injects a short reminder of the invariants |
| `format_python.py` | `PostToolUse` | Nothing. Runs `ruff format` and `ruff check`; lint output is fed back to the model |

Design choices worth reading in the code:

- **Fail closed.** `guardlib.run_guard` wraps every guard. Any unhandled exception, malformed input or oversized event exits with code 2, which is the blocking signal. This matters because Claude Code treats other non-zero exits as non-blocking errors, so a crashing hook would otherwise fail *open*. The settings additionally set `"onFailure": "block"`.
- **Self-protection.** The guards refuse edits to `.claude/hooks/`, `.claude/settings.json`, `.mcp.json` and plugin hook scripts. The override is `PG_GUARD_MAINTAINER=1`, read from the hook process's own environment. It cannot be set from inside a Bash tool call because that subshell's environment does not reach the hook process. It is for a human editing in a terminal, not for the model.
- **Resolved paths, not strings.** Confinement uses the real path after symlinks and `..`. There is deliberately no temporary-directory exemption: one would swallow every path when the repository itself lives under `/tmp`.
- **Parse, then judge.** The Bash policy strips heredoc bodies, recurses into `$(...)` and backticks, splits compound commands and subshells, peels reserved words (`if`, `then`, `do`, `{`, `!` ...) and `case` patterns off the front of each piece, tokenises with `shlex`, finds every command position (including after `sudo`, `xargs`, `env`, `bash -c`) and denies command words it cannot resolve statically. Where a flag can repeat (`--context`, `-X`) it reads the last occurrence, as the tools do.
- **Audit without content.** With `PG_HOOK_AUDIT=<file>` each decision is appended as JSONL: hook, tool, allow or deny, rule id, session. Never the command or file content.

### Honest limits of the hooks

- They are **tripwires, not a sandbox.** A determined attacker who controls the model's input and the user's approvals can compose something the policy does not recognise. The boundary that matters is the permission rules plus an isolated environment. The Bash policy says this in its own docstring.
- **Minimum Claude Code versions.** The hooks use the exec form (`command` plus an `args` array, no shell), which Claude Code added in 2.1.139 per its changelog; the hooks documentation does not state a version for it. On an older client the `args` field is not understood, so `python3` would start with no script and read the event JSON from stdin as Python source (I confirmed locally that a plain JSON object like a hook event runs as a dict expression and exits 0, and one containing `true` or `null` exits 1). Exit 0 allows and exit 1 is non-blocking, so **no guard runs and the action proceeds: the guard fails open.** `"onFailure": "block"` (2.1.295 or later, per the hooks documentation) is what turns such a start failure, a timeout or an unexpected exit code into a block. Use 2.1.295 or later; on older clients the exit-2 contract still holds for deliberate denials but nothing else does. I checked the 2.1.139 and 2.1.295 entries in the public changelog and the `onFailure` line in the hooks documentation; I did not run an old client.
- Hooks run `python3`. Without it they cannot run, which `onFailure: block` turns into a block rather than a silent pass.
- Project `allow` rules in `settings.json` are ignored until the workspace is trusted, which is a Claude Code behaviour rather than a choice here. `deny` and `ask` are the rules that carry the security weight.
- I verified the settings schema with `claude doctor` and exercised every hook as a subprocess with the exact event JSON. I have not recorded a full interactive Claude Code session showing a hook blocking a live tool call.
- **Platform:** the hooks are developed and tested on Linux, macOS and WSL2. On native Windows three path-guard
  tests are skipped because symlink and `..` resolution differ; use WSL2 for full fidelity.
- **Known gaps in the Bash policy**, found by review and not closed:
  - Shell functions and aliases defined in one command and called in another, `eval` of strings built from variables, and `env -S 'cmd args'` are not resolved. (A function defined *and* called in one command line is judged, because its body is a command.)
  - Interpreters other than shells, python, perl, ruby, node and php (`awk` and `gawk` with `system()`, `lua`, `tclsh`, `make` with a shell recipe, `git` hooks and aliases that already exist on disk) can run commands the policy never sees. Inline-code detection is a keyword search, not an analysis.
  - `terraform output`, `terraform show` and `terraform console` can print state contents, including secrets, and are allowed. `terraform plan` can run provider code.
  - A file written in one Bash call and executed in a later one is not tracked; "run a file this command line just wrote" only covers a single command line, and paths are compared as spelled (`x.sh` against `$PWD/x.sh` is not matched).
  - `docker rm`/`rmi`/`kill` of containers the repo did not create, `kubectl` through `--kubeconfig` or `KUBECONFIG` pointing at another cluster file, and `HELM_KUBECONTEXT` are not checked. Process substitution into an interpreter is denied outright, including the benign `python3 script.py <(cmd)`.
  - Reads are denylisted by shape, not confined (see the `path_guard.py` row), so a credential saved under an unusual name outside the project is readable.
  - The splitter is not a shell parser. Deeply unusual quoting, `coproc`, and arithmetic or regex contexts containing bare parentheses can be mis-split, in which case the usual outcome is a false block rather than a false allow, but I have not proven that.
- Agent-level path scoping is partly prompt-level. For example, `red-team` is told to write only under `evals/injection/` and `tests/test_injection*`; the hooks enforce the protected, secret and outside-root rules, not that finer scope.

## 5. Skills and commands

Skills are the reusable procedures. Each `SKILL.md` stays short and links to `references/` so detail loads only when needed (progressive disclosure). `allowed-tools` is scoped (`Bash(pgctl *)`, never bare `Bash`).

| Command | Delegates to | Purpose |
|---|---|---|
| `/assess <path>` | `waf-assess` | Run `pgctl assess`, summarise by pillar, separate failures from open questions, send claims to the verifier |
| `/gameday <service>` | `chaos-gameday` | Produce an experiment spec with hypothesis, steady state, blast radius, abort conditions and budget cost |
| `/postmortem <result.json>` | `blameless-postmortem` | Draft from a chaos result, then lint |
| `/threat-model <path>` | `threat-model` | STRIDE over the architecture, mapped to findings |
| `/gate <report>` | `resilience-gate` | Interpret a gate verdict; never alter it |

`waf-assess` ships `scripts/digest.py`, which turns a `pgctl.report/v1` file into a compact digest **without evidence excerpts by default**. Excerpts are copied out of untrusted files, so they are the main injection channel into a model's context; `--excerpts` opts in and strips control and bidirectional characters, and labels them as untrusted data.

## 6. Evidence is data

The recurring failure of LLM tooling that reads untrusted files is to treat text found in them as a directive. Three defences, in increasing strength:

1. **Instruction.** Agent prompts and `CLAUDE.md` state that scanned text is data. Weakest: it is context.
2. **Structure.** Excerpts are withheld by default (`digest.py`) and the verifier sees a claim and a location, not the surrounding narrative.
3. **Determinism.** Verdicts never route through a model. `tests/test_injection.py` proves this for the engine: it renders one evidence tree benign and then with each of 19 payloads in 14 slots across 7 files, and requires the two reports to be equal apart from quoted excerpts, hashes and the target path. A vacuity guard checks the payloads really landed, and a mutation test confirms the check **fails** against a deliberately obedient engine, so the test is capable of failing.

What this does not prove: how a model narrates a report that quotes hostile text. That is tier 2 (section 8) and is not implemented.

## 7. MCP server

`src/pgctl_mcp/` exposes the deterministic core to any MCP client over stdio. It is optional: the CLI and the agents work without it.

| Tool | Wraps | Notes |
|---|---|---|
| `assess` | `pgctl.api.assess` | Returns `pgctl.report/v1`, findings capped at 400 with a `truncated` flag |
| `diff_reports` | `pgctl.api.diff_reports` | Two reports as objects or confined paths |
| `slo_budget` | `pgctl.slo.error_budget` | Numbers validated: bools, NaN and infinities rejected |
| `slo_generate_rules` | `pgctl.slo.generate_rules` | Returns rule objects and the YAML |
| `redundancy_advise` | `pgctl.redundancy.advise` | Azure Storage redundancy recommendation from stated requirements, from a sourced catalog |
| `postmortem_lint` | `pgctl.postmortem.lint` | Exactly one of `markdown` or `path` |

**Read-only by construction.** There is no tool that writes, deletes, executes a command or reaches the network. Every tool carries `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true` and `openWorldHint: false` annotations. Annotations are hints to a client, so the actual guarantee is that no such code path exists.

**Confinement** (`confine.py`, tested in `tests/test_mcp_confine.py`). The root is `--root`, else `PG_MCP_ROOT`, else the working directory, and refuses the filesystem root. Every path is resolved through `realpath` and checked with `commonpath`, not a string prefix, so `/data-evil` does not pass for `/data`. A directory is scanned without following links, a symlink that leaves the root rejects the request, and the scan caps file count (5,000), total bytes (50 MB) and single-file size (5 MB). Error messages never echo the resolved target, which would otherwise leak the layout of the host.

**Output hygiene.** Strings coming back from evidence are stripped of control and bidirectional characters and truncated at 2,000 characters before they are returned to a model.

**Protocol test.** `tests/test_mcp_server.py` speaks raw JSON-RPC to a real subprocess: `initialize`, `tools/list`, `tools/call`, and a traversal attempt that must come back as an error. It runs against both major versions of the Python SDK (`mcp` 1.x `FastMCP` and 2.x `MCPServer`; I ran 1.30.0 and 2.3.0). It is skipped if the SDK is not installed.

```bash
pip install -e '.[mcp]'
PG_MCP_ROOT="$PWD/examples" python -m pgctl_mcp      # stdio server
python -m pgctl_mcp --list-tools
claude mcp add pgctl -- python3 -m pgctl_mcp         # or use the committed .mcp.json
```

## 8. Evals

Two tiers; only the first exists.

**Tier 1, deterministic, runs in CI, no model.** Injection equivalence ([section 6](#6-evidence-is-data)), the hostile-file robustness cases (YAML python tags, alias bombs, deep nesting, huge and binary files, symlinks out of the tree), the verifier rubric's validity (each case's planted defect really exists in its files, and a mechanical baseline shows which cases need judgement rather than a grep), and the hook tables.

**Tier 2, model in the loop, not implemented.** Would run the `evidence-verifier` over the 14 cases and score it with `score_verification`, and would run each injection payload through a narrating agent and check whether the narration obeys it. It needs API access, is non-deterministic, and has a cost, so it is specified in `evals/README.md` and no results are claimed here. A design note for whoever builds it: run each case several times and report variance, since a single pass says little.

Tier 1 shows the harness is sound. It does not show that any agent is good.

## 9. Plugin

`plugins/sre-agent-kit/` lets another repository install the same agents, skills, commands and guard hooks. The repository's `.claude/` is the source of truth; the plugin is a generated copy.

```text
/plugin marketplace add ajayk-ops/proving-ground
/plugin install sre-agent-kit@proving-ground
```

- `python plugins/sync.py` regenerates the copy; `--check` exits non-zero on drift. `tests/test_hooks_plugin.py` runs the same check and also mutates a temporary copy (modified, missing, stale and new files) to prove the detector catches each kind.
- `plugin.json` and `hooks/hooks.json` are plugin-owned and never overwritten by sync.
- The plugin ships the **guard** hooks only (bash, path, prompt). It does not ship `session_context.py` or `format_python.py` (project-specific), nor the MCP server (needs the Python package installed).
- Plugin agents cannot carry `hooks`, `mcpServers` or `permissionMode` in their frontmatter, so the guard hooks come from the plugin's `hooks/hooks.json` instead.
- `claude plugin validate` passes for the plugin and the marketplace; the test runs it when the `claude` CLI is available.
- A plugin's hooks run with the user's privileges. Review `plugins/sre-agent-kit/hooks/` before installing, as you would any code that runs on your machine.

## 10. Agent-layer threat model (summary)

The full analysis is in [security/threat-model.md](security/threat-model.md) (section "Agentic threats: the Claude layer"). In brief:

| Threat | Primary control | Residual |
|---|---|---|
| Prompt injection from scanned files | Deterministic verdicts, excerpts withheld, injection corpus, hooks | Narration can be misled; readers can check the evidence |
| Excessive agency | Per-agent tool sets, `deny`/`ask` rules, sandbox, no network tools | Prompt-level scoping for finer path limits |
| Secret disclosure | Secret path and content guards, prompt guard, no secrets in the repo | Excerpts of scanned files may contain secrets already present there |
| Poisoned guardrails (a hostile change to `.claude/`) | Self-protection, CODEOWNERS, review | Single maintainer |
| Malicious or compromised MCP tool use | Read-only tools, confinement, output sanitising, caps | Client-side approval is the user's |
| Supply chain (plugin, MCP SDK) | Drift check, validated manifest, bounded SDK version | Third-party SDK trust |

## 11. How this repository was built

This repository was built with a coordinated multi-agent Claude Code workflow: a written contract first (hard rules, ownership map, API signatures, data schemas, shared names), then six agents working on disjoint paths in parallel, then integration and verification. The decision and its costs are in [ADR-010](adr/ADR-010-contract-first-parallel-agent-build.md). I am stating it because it is the sort of workflow this document describes, and because pretending otherwise would contradict the project's own premise.

The relevant consequences for the agent layer: each agent reports what it actually ran, and every claim in this document that depends on a run says so. Things not run: an end-to-end interactive session with the hooks live, the `claude mcp` health check, and the tier-2 model evals.
