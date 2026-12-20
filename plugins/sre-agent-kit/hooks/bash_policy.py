"""Policy rules for the Bash guard: pure functions from command text to a Decision.

Layout of the analysis (each stage can only *add* findings):

    script -> strip heredocs -> recurse into shell heredoc bodies / ``$(...)`` / backticks
           -> split into simple commands -> tokenise (shlex undoes quoting tricks)
           -> per command: generic checks (secrets, protected files) on every token,
              then program-specific rules on every *command position*.

A command position is token 0 and, after a wrapper such as ``sudo``/``env``/``xargs``/
``timeout``/``find``, every later token (wrappers take option arguments we do not model,
so we look at all of them).  That is why ``sudo -u ops terraform apply`` and
``xargs -n1 rm -rf`` are caught while ``git rm -r --cached x`` (``git`` is not a
wrapper) is not mistaken for ``rm -r``.

Shell grammar is handled by the splitter and by ``_strip_grammar``: subshells ``( ... )``,
reserved words (``if``/``then``/``do``/``{``/``!`` ...) and ``case`` patterns are peeled off so
the command inside is judged like any other.

This is a tripwire for the common and the clever-but-plausible, not a sandbox: it cannot
resolve ``x=rm; $x -rf /`` (so dynamic command words are denied outright), follow shell
functions or aliases, or see code inside scripts it is not shown.  The real boundary is the
permission rules plus an isolated environment; see docs/agentic-workflow.md ("Honest limits"
lists the known gaps).
"""

from __future__ import annotations

import glob
import os
import posixpath
import re

from guardlib import ALLOW, Decision, deny, is_protected_path, is_secret_path, maintainer_override
from shellparse import (
    Parsed,
    Segment,
    command_substitutions,
    split_segments,
    strip_heredocs,
    tokenize,
)

MAX_DEPTH = 5
MAX_COMMAND_CHARS = 50_000
_KIND_CONTEXT = re.compile(r"^kind-[a-z0-9][a-z0-9-]*$")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PYTHON = re.compile(r"^python[0-9.]*$")
_DOWNLOADER_SUBST = re.compile(
    r"(?:<|\$)\(\s*(?:[\w./-]*/)?(?:curl|wget)\b|`\s*(?:[\w./-]*/)?(?:curl|wget)\b"
)
# Words that may precede a command in shell grammar without being the command: ``if cmd``,
# ``then cmd``, ``! cmd``, ``{ cmd; }``.  Each is peeled off before command positions are read.
_LEADING_RESERVED = frozenset(
    ["!", "{", "then", "do", "else", "elif", "if", "while", "until", "coproc"]
)
# Segments that open a block (and so may inherit a pipe as their stdin) and the ones that end it.
_BLOCK_OPEN = frozenset(["{", "if", "while", "until", "for", "select", "case"])
_BLOCK_CLOSE = frozenset(["}", "fi", "done", "esac"])
# ``for``/``select``/``case`` lines only list words and patterns; nothing on them executes.
_WORD_LIST_HEADS = frozenset(["for", "select", "case"])
# Environment variables that silently repoint a tool at another daemon or inject git config.
_TAMPER_ENV = re.compile(
    r"^(?:DOCKER_HOST|DOCKER_CONTEXT|CONTAINER_HOST|GIT_CONFIG_COUNT|GIT_CONFIG_PARAMETERS)="
)
_INLINE_DANGER = re.compile(
    r"os\.(?:system|popen|exec\w*|remove|rmdir|removedirs|unlink)|subprocess|shutil\.rmtree|"
    r"\bsocket\b|urllib|http\.client|requests\.|__import__|\beval\(|\bexec\(|"
    r"child_process|\bfs\.(?:rm|unlink)|\bsystem\(|\bpopen\(|Net::HTTP|File\.delete|FileUtils"
)

WRAPPERS = frozenset(
    [
        "sudo",
        "doas",
        "env",
        "timeout",
        "nice",
        "nohup",
        "time",
        "command",
        "builtin",
        "exec",
        "xargs",
        "stdbuf",
        "watch",
        "setsid",
        "ionice",
        "flock",
        "chroot",
        "unshare",
        "nsenter",
        "strace",
        "ltrace",
        "runuser",
        "su",
        "parallel",
        "find",
        "script",
        "busybox",
        "systemd-run",
    ]
)
SHELLS = frozenset(["sh", "bash", "zsh", "dash", "ksh", "ash"])
INTERPRETER_SINKS = SHELLS | {"source", ".", "eval", "perl", "ruby", "node", "php", "xargs"}
# Programs that execute text they are handed.  ``xargs`` is excluded: it runs *other* programs
# and is reviewed through the wrapper logic instead.
SCRIPT_RUNNERS = SHELLS | {"source", ".", "perl", "ruby", "node", "php"}
# Options after which the next token is a value, not the script (shells; interpreters).
_SHELL_VALUE_OPTS = frozenset(["-o", "+o", "-O", "+O", "--rcfile", "--init-file"])
_CODE_FLAGS = frozenset(["-c", "-m", "-e", "-E", "-p", "-r", "--eval", "--print"])
_STDIN_SCRIPTS = frozenset(["-", "/dev/stdin", "/proc/self/fd/0"])
CLOUD_CLIS = frozenset(["az", "aws", "gcloud", "azd", "ibmcloud", "oci", "doctl"])
NETWORK_SHELLS = frozenset(["nc", "ncat", "netcat", "socat", "telnet"])
DISK_DESTROYERS = frozenset(["mkfs", "shred", "wipefs", "fdisk", "parted"])
TF_PROGRAMS = frozenset({"terraform", "tofu", "terragrunt"})
TF_DENY = frozenset(
    [
        "apply",
        "destroy",
        "import",
        "taint",
        "untaint",
        "force-unlock",
        "refresh",
        "login",
        "logout",
        "run-all",
    ]
)
TF_STATE_DENY = frozenset(["rm", "mv", "push", "replace-provider", "pull"])
KUBECTL_READ = frozenset(
    [
        "get",
        "describe",
        "logs",
        "top",
        "version",
        "explain",
        "api-resources",
        "api-versions",
        "cluster-info",
        "events",
        "diff",
        "wait",
        "completion",
        "options",
        "kustomize",
    ]
)
KUBECTL_VALUE_FLAGS = frozenset(
    [
        "-n",
        "--namespace",
        "--context",
        "--cluster",
        "--user",
        "--kubeconfig",
        "-s",
        "--server",
        "--token",
        "--as",
        "--as-group",
        "--request-timeout",
        "--cache-dir",
        "-v",
        "--v",
        "--certificate-authority",
        "--client-certificate",
        "--client-key",
        "--tls-server-name",
        "-l",
        "--selector",
        "-o",
        "--output",
    ]
)
HELM_MUTATING = frozenset(["install", "upgrade", "uninstall", "delete", "rollback"])
HELM_VALUE_FLAGS = frozenset(
    [
        "-n",
        "--namespace",
        "--kube-context",
        "--kubeconfig",
        "--kube-apiserver",
        "--kube-as-user",
        "--kube-as-group",
        "--kube-ca-file",
        "--kube-token",
        "--kube-tls-server-name",
        "--burst-limit",
        "--qps",
        "--registry-config",
        "--repository-cache",
        "--repository-config",
        "--content-cache",
        "--log-level",
    ]
)
DOCKER_GLOBAL_VALUE_FLAGS = frozenset(
    ["-H", "--host", "--context", "-c", "--config", "-l", "--log-level"]
    + ["--tlscacert", "--tlscert", "--tlskey", "--url", "--connection", "--identity"]
)
# Container-runtime flags whose value matters to the checks below.
DOCKER_VALUE_FLAGS = frozenset(
    ["-v", "--volume", "--mount", "--pid", "--net", "--network", "--ipc", "--uts", "--userns"]
    + ["--cgroupns", "--cap-add", "--security-opt", "--device", "--device-cgroup-rule"]
)
DOCKER_HOST_NAMESPACES = frozenset(["--pid", "--net", "--network", "--ipc", "--uts", "--userns"])
DOCKER_HOST_NAMESPACES |= frozenset(["--cgroupns"])
# Host directories that must never be bind-mounted into a container the agent starts.
HOST_MOUNT_EXACT = frozenset(
    ["/", "~", "$HOME", "${HOME}", "/var", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/home"]
)
HOST_MOUNT_TREES = (
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/boot",
    "/root",
    "/run",
    "/var/run",
    "/var/lib/docker",
    "/var/lib/kubelet",
)
_RUNTIME_SOCKET = re.compile(r"(docker|podman|containerd|crio|cri-dockerd)\.sock")
GIT_CONFIG_EXEC_KEYS = frozenset(
    [
        "core.fsmonitor",
        "core.sshcommand",
        "core.pager",
        "core.editor",
        "core.askpass",
        "credential.helper",
        "gpg.program",
        "diff.external",
        "sequence.editor",
    ]
)
GIT_CONFIG_EXEC_PREFIXES = ("alias.", "filter.", "url.", "include.", "includeif.", "hook.")
GIT_CONFIG_EXEC_SUFFIXES = (".helper", ".textconv", ".command", ".driver", ".cmd", ".program")
GIT_READERS = frozenset(
    [
        "diff",
        "log",
        "show",
        "status",
        "blame",
        "ls-files",
        "grep",
        "shortlog",
        "cat-file",
        "rev-parse",
        "add",
        "commit",
        "branch",
        "tag",
        "remote",
        "fetch",
        "ls-tree",
        "describe",
    ]
)
READERS = frozenset(
    [
        "cat",
        "ls",
        "head",
        "tail",
        "grep",
        "rg",
        "egrep",
        "fgrep",
        "diff",
        "wc",
        "file",
        "stat",
        "less",
        "more",
        "bat",
        "sha256sum",
        "md5sum",
        "nl",
        "find",
        "tree",
        "test",
        "[",
        "echo",
        "printf",
        "pgctl",
        "pytest",
    ]
)
DOWNLOADERS = frozenset({"curl", "wget"})
# curl/wget options that send local data somewhere.  Long options are matched as unambiguous
# prefixes (curl accepts ``--data-bin``), short ones are found inside clusters (``-sd@.env``).
UPLOAD_LONG = (
    "--data",
    "--data-binary",
    "--data-raw",
    "--data-urlencode",
    "--data-ascii",
    "--form",
    "--form-string",
    "--upload-file",
    "--json",
    "--post-data",
    "--post-file",
    "--body-data",
    "--body-file",
)
CURL_VALUE_SHORT = frozenset("AbcCdDeEFHKmoPQrtTuUwxXyYz")


def evaluate_command(command: str, depth: int = 0) -> Decision:
    """Decide whether the shell text ``command`` may run.  First violation wins."""
    if depth > MAX_DEPTH:
        return deny("bash.too-deep", "command nests shells/substitutions too deeply to review")
    if len(command) > MAX_COMMAND_CHARS:
        return deny("bash.too-long", "command is too long to review; put it in a script file")
    heredocs = strip_heredocs(command)
    for body in heredocs.shell_bodies:
        if not (verdict := evaluate_command(body, depth + 1)).allowed:
            return verdict
    for code in heredocs.code_bodies:
        if _INLINE_DANGER.search(code):
            return _inline_denial()
    for inner in command_substitutions(heredocs.text):
        if not (verdict := evaluate_command(inner, depth + 1)).allowed:
            return verdict
    return _evaluate_segments(heredocs.text, depth)


def _inline_denial() -> Decision:
    return deny(
        "bash.inline-code",
        "inline interpreter code that spawns processes, deletes files or opens sockets is "
        "blocked; write a script file (reviewable, and covered by the path guard) instead",
    )


def _evaluate_segments(text: str, depth: int) -> Decision:
    feeder_is_downloader = False
    inherited: list[bool] = []  # per open block ({ if while ...): stdin came from a pipe
    written: set[str] = set()  # files this command line has already created
    for seg in split_segments(text):
        piped = seg.piped or any(inherited)
        if not piped:
            feeder_is_downloader = False
        if seg.pattern:
            continue
        parsed = tokenize(seg.text)
        head = _drop_assignments(parsed.argv)
        if head and head[0] in _BLOCK_OPEN:
            inherited.append(piped)
        elif head and head[0] in _BLOCK_CLOSE and inherited:
            inherited.pop()
        argv = _strip_grammar(head)
        if head and head[0] in _WORD_LIST_HEADS:
            argv = []  # ``for x in a b``, ``case $x in``: words and patterns, nothing runs
        positions = _command_positions(argv) if argv else []
        programs = [posixpath.basename(argv[i]) for i in positions]
        if programs and programs[0] in DOWNLOADERS:
            feeder_is_downloader = True
        elif feeder_is_downloader and any(_is_sink(p) for p in programs):
            return deny(
                "bash.curl-pipe-shell",
                "piping a download into an interpreter executes unreviewed code",
            )
        if any(_is_sink(p) for p in programs) and _DOWNLOADER_SUBST.search(seg.text):
            return deny("bash.curl-pipe-shell", "executing the output of curl/wget is blocked")
        if not (verdict := _check_generated_code(seg, argv, positions, piped, written)).allowed:
            return verdict
        written.update(_written_files(parsed, argv))
        if not (verdict := _evaluate_parsed(parsed, argv, depth)).allowed:
            return verdict
    return ALLOW


def _strip_grammar(argv: list[str]) -> list[str]:
    """Peel assignments and reserved words off the front: ``then X=1 terraform apply``."""
    while True:
        argv = _drop_assignments(argv)
        if argv and argv[0] == "function":
            argv = argv[2:]
        elif argv and argv[0] in _LEADING_RESERVED:
            argv = argv[1:]
        else:
            return argv


def _check_generated_code(
    seg: Segment, argv: list[str], positions: list[int], piped: bool, written: set[str]
) -> Decision:
    """Deny text that is *generated* and then executed, which no static rule can review.

    Three shapes: a pipe into a shell or interpreter (``printf ... | bash``), process
    substitution into one (``bash <(echo ...)``), and running a file the same command line
    just wrote (``echo ... > x.sh && sh x.sh``).  The fix for the agent is always the same:
    write the script to a file in one step, let the path guard and review see it, run it later.
    """
    for i in positions:
        program = posixpath.basename(argv[i])
        args = argv[i + 1 :]
        is_runner = program in SCRIPT_RUNNERS or bool(_PYTHON.match(program))
        if is_runner and seg.procsub:
            return deny(
                "bash.pipe-to-shell",
                f"process substitution into {program} runs generated code the guard cannot "
                "review; write the script to a file first",
            )
        if is_runner and piped and _reads_code_from_stdin(program, args):
            return deny(
                "bash.pipe-to-shell",
                f"piping text into {program} runs generated code the guard cannot review; "
                "write the script to a file first",
            )
        script = _script_arg(program, args) if is_runner else None
        for candidate in (argv[i], script):
            if candidate and posixpath.normpath(candidate) in written:
                return deny(
                    "bash.exec-written-file",
                    f"{candidate!r} was written earlier in this same command; running a file "
                    "you just generated skips review. Create it, then run it in a later step.",
                )
    return ALLOW


def _positional_args(args: list[str]) -> list[str]:
    """Non-option arguments, skipping the values of options that take one."""
    out: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a in _SHELL_VALUE_OPTS:
            skip = True
        elif a == "-" or not a.startswith(("-", "+")):
            out.append(a)
    return out


def _script_arg(program: str, args: list[str]) -> str | None:
    """The file a shell or interpreter will run, if the command line names one."""
    if _PYTHON.match(program) and any(a in ("-c", "-m") for a in args):
        return None
    if program not in ("source", ".") and any(a in _CODE_FLAGS for a in args):
        return None
    positional = _positional_args(args)
    return positional[0] if positional else None


def _reads_code_from_stdin(program: str, args: list[str]) -> bool:
    """True when this runner will take its *program text* from standard input."""
    if program in SHELLS and "-s" in args:
        return True
    if any(a in _CODE_FLAGS for a in args) or any(
        a.startswith("-") and not a.startswith("--") and "c" in a and program in SHELLS
        for a in args
    ):
        return False
    script = _script_arg(program, args)
    if program in ("source", "."):
        return script in _STDIN_SCRIPTS or (script or "").startswith("/dev/fd/")
    return script is None or script in _STDIN_SCRIPTS


def _written_files(parsed: Parsed, argv: list[str]) -> set[str]:
    """Files this one command creates: redirects, ``tee FILE``, ``curl -o FILE``."""
    out = {posixpath.normpath(t) for t in parsed.writes if not t.startswith("/dev/")}
    for i in _command_positions(argv) if argv else []:
        program = posixpath.basename(argv[i])
        args = argv[i + 1 :]
        if program == "tee":
            out.update(posixpath.normpath(a) for a in args if not a.startswith("-"))
        elif program in DOWNLOADERS:
            for j, a in enumerate(args[:-1]):
                if a in ("-o", "--output", "-O", "--output-document"):
                    out.add(posixpath.normpath(args[j + 1]))
            out.update(
                posixpath.normpath(a.split("=", 1)[1])
                for a in args
                if a.startswith(("--output=", "--output-document="))
            )
    return out


def _is_sink(program: str) -> bool:
    return program in INTERPRETER_SINKS or bool(_PYTHON.match(program))


def _drop_assignments(argv: list[str]) -> list[str]:
    i = 0
    while i < len(argv) and _ASSIGNMENT.match(argv[i]):
        i += 1
    return argv[i:]


def _evaluate_parsed(parsed: Parsed, argv: list[str], depth: int) -> Decision:
    for target in parsed.writes:
        if not (verdict := _check_write_target(target)).allowed:
            return verdict
    for tok in parsed.argv + parsed.reads:
        if not (verdict := _check_secret_token(tok)).allowed:
            return verdict
    for tok in parsed.argv + parsed.reads + parsed.writes:
        if "/dev/tcp/" in tok or "/dev/udp/" in tok:
            return deny(
                "bash.network-tool",
                "bash's /dev/tcp and /dev/udp open raw sockets (reverse shell / exfiltration)",
            )
        if _TAMPER_ENV.match(tok):
            return deny(
                "bash.env-tamper",
                f"{tok.split('=', 1)[0]} repoints the tool at another daemon or injects git "
                "configuration (hook bypass); do not set it from an agent command",
            )
    if not argv:
        return ALLOW
    if argv[0] not in ("[", "[[") and re.search(r"[$`*?\[]", argv[0]):  # ``[`` is the test builtin
        return deny(
            "bash.dynamic-command",
            f"command word {argv[0]!r} is computed at run time and cannot be reviewed; "
            "write the literal command",
        )
    for i in _command_positions(argv):
        program = posixpath.basename(argv[i])
        for herestring in parsed.herestrings:
            if program in SHELLS or program in ("source", "."):
                if not (verdict := evaluate_command(herestring, depth + 1)).allowed:
                    return verdict
            elif (_PYTHON.match(program) or program in ("perl", "ruby", "node", "php")) and (
                _INLINE_DANGER.search(herestring)
            ):
                return _inline_denial()
    for i in _command_positions(argv):
        if not (verdict := _check_command(argv[i:], depth)).allowed:
            return verdict
    return _check_protected_args(argv)


def _command_positions(argv: list[str]) -> list[int]:
    positions = [0]
    if posixpath.basename(argv[0]) in WRAPPERS:
        positions.extend(range(1, len(argv)))
    return positions


def _check_secret_token(tok: str) -> Decision:
    """Block tokens naming credential files, including via ``--opt=path``, ``~`` and globs."""
    # ``@file`` (curl -d@.env), ``name=@file`` and ``a:b`` forms hide the path behind a prefix.
    candidates = {tok, tok.split("=", 1)[-1], *re.split(r"[=@:;,]", tok)} - {""}
    expanded = {os.path.expanduser(c) for c in candidates} | candidates
    for cand in list(expanded):
        if any(ch in cand for ch in "*?[") and len(cand) < 512:
            expanded.update(glob.glob(cand)[:200])
    for cand in expanded:
        if is_secret_path(cand):
            return deny(
                "bash.secret-path",
                f"{tok!r} refers to a credential file; agents never read or move secrets. "
                "Use a *.example template or ask the user to supply values out of band.",
            )
    return ALLOW


def _check_write_target(target: str) -> Decision:
    if is_protected_path(target) and not maintainer_override():
        return deny(
            "bash.protected-write",
            f"redirecting output into {target!r} would modify the guardrails; a human edits "
            "hooks and settings (or starts Claude Code with PG_GUARD_MAINTAINER=1)",
        )
    if is_secret_path(target):
        return deny("bash.secret-path", f"writing to credential file {target!r} is blocked")
    return ALLOW


def _check_protected_args(argv: list[str]) -> Decision:
    """Non-read-only programs may not name guardrail files (``sed -i``, ``cp``, ``mv`` ...)."""
    if maintainer_override() or not any(is_protected_path(t) for t in argv[1:]):
        return ALLOW
    program = posixpath.basename(argv[0])
    if program == "git" and _git_subcommand(argv) in GIT_READERS:
        return ALLOW
    if program == "ruff" and _ruff_is_readonly(argv):
        return ALLOW
    if program in READERS:
        return ALLOW
    return deny(
        "bash.protected-write",
        f"{program!r} names a guardrail file (.claude/hooks, .claude/settings*.json, .mcp.json, "
        ".git); only read-only commands may touch them",
    )


def _ruff_is_readonly(argv: list[str]) -> bool:
    if "--fix" in argv or "--unsafe-fixes" in argv:
        return False
    return "format" not in argv or "--check" in argv or "--diff" in argv


def _check_command(argv: list[str], depth: int) -> Decision:
    program = posixpath.basename(argv[0])
    args = argv[1:]
    if program in TF_PROGRAMS:
        return _check_terraform(args)
    if program in ("kubectl", "oc"):
        return _check_kubectl(args)
    if program == "helm":
        return _check_helm(args)
    if program == "rm":
        return _check_rm(args)
    if program == "git":
        return _check_git(args)
    if program in SHELLS:
        return _check_shell(args, depth)
    if program == "eval":
        return evaluate_command(" ".join(args), depth + 1)
    if program in DOWNLOADERS:
        return _check_downloader(program, args)
    if program in CLOUD_CLIS:
        return deny(
            "bash.cloud-cli",
            f"{program} could change real cloud resources; this repo works on files and kind only",
        )
    if program in NETWORK_SHELLS:
        return deny(
            "bash.network-tool",
            f"{program} opens raw network channels (exfiltration / reverse shell)",
        )
    if program == "docker" or program == "podman":
        return _check_docker(args)
    if program == "printenv" or (program == "env" and not _env_runs_command(args)):
        return deny(
            "bash.env-dump",
            "dumping the environment exposes secrets; read the specific variable you need",
        )
    if program in DISK_DESTROYERS or program.startswith("mkfs"):
        return deny("bash.disk-destroy", f"{program} destroys data on block devices")
    if program == "dd" and any(a.startswith("of=/dev/") for a in args):
        return deny("bash.disk-destroy", "dd to a device node destroys data")
    if program in ("chmod", "chown") and _is_recursive_on_root(args):
        return deny("bash.recursive-root", f"recursive {program} on a root-level path")
    if program == "find" and "-delete" in args:
        return deny("bash.rm-recursive", "find -delete is a recursive removal; use make clean")
    if program in ("export", "declare", "typeset") and "-p" in args:
        return deny("bash.env-dump", "dumping exported variables exposes secrets")
    if _PYTHON.match(program) or program in ("perl", "ruby", "node", "php"):
        return _check_inline_code(args)
    return ALLOW


def _check_terraform(args: list[str]) -> Decision:
    sub = next((a for a in args if not a.startswith("-")), "")
    rest = args[args.index(sub) + 1 :] if sub else []
    if sub in TF_DENY or any(a in ("apply", "destroy") for a in args):
        return deny(
            "bash.terraform-mutate",
            f"terraform {sub or 'apply/destroy'} changes real infrastructure or state; agents may "
            "only plan/validate/fmt/show. A human applies reviewed plans.",
        )
    if sub == "state" and rest and rest[0] in TF_STATE_DENY:
        return deny("bash.terraform-mutate", f"terraform state {rest[0]} edits state; blocked")
    if sub == "workspace" and rest and rest[0] in ("delete", "new", "select"):
        return deny(
            "bash.terraform-mutate",
            f"terraform workspace {rest[0]} changes where state lives; blocked",
        )
    return ALLOW


def _flag_value(args: list[str], name: str) -> str | None:
    """Value of ``name`` as the tool would see it: the LAST occurrence wins (kubectl, helm and
    curl all let a later flag override an earlier one), and nothing after ``--`` is a flag."""
    value: str | None = None
    for i, a in enumerate(args):
        if a == "--":
            break
        if a == name and i + 1 < len(args):
            value = args[i + 1]
        elif a.startswith(name + "="):
            value = a.split("=", 1)[1]
        elif len(name) == 2 and a.startswith(name) and not a.startswith("--"):
            value = a[2:]  # attached short form: -XPOST
    return value


def _subcommand(args: list[str], value_flags: frozenset[str]) -> tuple[str, list[str]]:
    """First non-flag argument, skipping the values of global flags that take one."""
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-"):
            i += 1 if ("=" in a or a not in value_flags) else 2
            continue
        return a, args[i + 1 :]
    return "", []


def _check_kubectl(args: list[str]) -> Decision:
    sub, rest = _subcommand(args, KUBECTL_VALUE_FLAGS)
    context = _flag_value(args, "--context")
    on_kind = bool(context and _KIND_CONTEXT.match(context))
    if sub in KUBECTL_READ or sub == "":
        return ALLOW
    if sub == "rollout" and rest[:1] in (["status"], ["history"]):
        return ALLOW
    if sub == "auth" and rest[:1] == ["can-i"]:
        return ALLOW
    if sub == "config":
        verb = rest[0] if rest else ""
        if verb in ("view", "get-contexts", "current-context", "get-clusters", "get-users"):
            return ALLOW
        if verb == "use-context" and len(rest) > 1 and _KIND_CONTEXT.match(rest[1]):
            return ALLOW
        return deny(
            "bash.kubectl-context",
            f"kubectl config {verb} can repoint the session at a real cluster; only kind-*",
        )
    if _flag_value(args, "--dry-run") == "client":
        return ALLOW
    if on_kind:
        return ALLOW
    return deny(
        "bash.kubectl-context",
        f"kubectl {sub} must name a local kind cluster explicitly (--context kind-<name>); "
        "the current-context may be a real cluster",
    )


def _check_helm(args: list[str]) -> Decision:
    sub, _rest = _subcommand(args, HELM_VALUE_FLAGS)
    if sub not in HELM_MUTATING:
        return ALLOW
    context = _flag_value(args, "--kube-context")
    if context and _KIND_CONTEXT.match(context):
        return ALLOW
    if "--dry-run" in args or _flag_value(args, "--dry-run") == "client":
        return ALLOW
    return deny(
        "bash.helm-context", f"helm {sub} must pass --kube-context kind-<name> (or --dry-run)"
    )


def _check_rm(args: list[str]) -> Decision:
    for a in args:
        if a == "--recursive" or (
            a.startswith("-") and not a.startswith("--") and set(a) & {"r", "R"}
        ):
            return deny(
                "bash.rm-recursive",
                "recursive rm is blocked (a bad variable becomes data loss); use `make clean`",
            )
    if any(a in ("/", "/*", "~", "~/", "$HOME") for a in args):
        return deny("bash.rm-recursive", "rm of a root or home path")
    return ALLOW


def _git_subcommand(argv: list[str]) -> str:
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"):
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            return a
    return ""


def _is_long_opt(arg: str, full: str, min_len: int) -> bool:
    """git accepts any unambiguous prefix of a long option (``--no-ver`` for ``--no-verify``)."""
    name = arg.split("=", 1)[0]
    return len(name) >= min_len and full.startswith(name)


def _git_config_denial(assignment: str) -> Decision:
    """Deny ``-c key=value`` / ``git config key value`` pairs that disable hooks or run code."""
    key = assignment.split("=", 1)[0].strip().lower()
    if key.endswith("hookspath"):
        return deny(
            "bash.git-no-verify",
            "core.hooksPath redirects git hooks and defeats the repo's own commit/push checks",
        )
    if (
        key in GIT_CONFIG_EXEC_KEYS
        or key.startswith(GIT_CONFIG_EXEC_PREFIXES)
        or key.endswith(GIT_CONFIG_EXEC_SUFFIXES)
    ):
        return deny(
            "bash.git-config",
            f"git config {key} can run arbitrary programs (aliases, pagers, filters, helpers)",
        )
    return ALLOW


def _check_git(args: list[str]) -> Decision:
    argv = ["git", *args]
    i = 1
    while i < len(argv) and argv[i].startswith("-"):  # global options before the subcommand
        a = argv[i]
        if a == "-c" and i + 1 < len(argv):
            if not (verdict := _git_config_denial(argv[i + 1])).allowed:
                return verdict
            i += 1
        elif a.startswith("-c") and len(a) > 2 and not a.startswith("--"):
            if not (verdict := _git_config_denial(a[2:])).allowed:
                return verdict
        elif a.startswith("--config-env="):
            if not (verdict := _git_config_denial(a.split("=", 1)[1])).allowed:
                return verdict
        elif a in ("-C", "--git-dir", "--work-tree", "--namespace", "--exec-path"):
            i += 1
        i += 1
    sub = _git_subcommand(argv)
    rest = argv[argv.index(sub) + 1 :] if sub else []
    shorts = "".join(a[1:] for a in rest if a.startswith("-") and not a.startswith("--"))
    if sub == "config":
        positional = [a for a in rest if not a.startswith("-")]
        reading = any(
            a in ("--get", "--get-all", "--list", "-l", "--unset", "--unset-all") for a in rest
        )
        if len(positional) >= 2 and not reading:
            verdict = _git_config_denial(positional[0])
            if not verdict.allowed:
                return verdict
    if sub == "push":
        refspec_force = any(
            a.startswith("+") or a.startswith(":") for a in rest if not a.startswith("-")
        )
        if (
            "f" in shorts
            or refspec_force
            or any(
                a in ("--mirror", "--delete", "--prune")
                or _is_long_opt(a, "--force", 5)
                or a.startswith(("--force", "--delete"))
                for a in rest
            )
        ):
            return deny(
                "bash.git-force", "forced/destructive git push rewrites shared history; blocked"
            )
    if any(_is_long_opt(a, "--no-verify", 6) for a in rest) or (sub == "commit" and "n" in shorts):
        return deny(
            "bash.git-no-verify", "skipping commit/push hooks defeats the repo's own checks"
        )
    return ALLOW


def _check_shell(args: list[str], depth: int) -> Decision:
    for i, a in enumerate(args):
        if a.startswith("-") and not a.startswith("--") and "c" in a and i + 1 < len(args):
            return evaluate_command(args[i + 1], depth + 1)
    return ALLOW


def _is_upload_long(name: str) -> bool:
    return len(name) >= 4 and any(u.startswith(name) for u in UPLOAD_LONG)


def _check_downloader(program: str, args: list[str]) -> Decision:
    """curl/wget may fetch.  Anything that sends local data out, or reads its options from a
    file we cannot see, is exfiltration-shaped."""
    method = "GET"
    uploads = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            break
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            if _is_upload_long(name) or (len(name) >= 5 and "--config".startswith(name)):
                uploads = True
            elif len(name) >= 5 and ("--request".startswith(name) or "--method".startswith(name)):
                method = value if eq else (args[i + 1] if i + 1 < len(args) else "")
                i += 0 if eq else 1
        elif (
            program == "curl" and a.startswith("-") and len(a) > 1
        ):  # wget has no short upload flags
            for j, ch in enumerate(a[1:], start=1):
                if ch in "dFTK":  # -d/-F/-T send data, -K reads options from a file
                    uploads = True
                elif ch == "X":
                    method = a[j + 1 :] or (args[i + 1] if i + 1 < len(args) else "")
                    i += 0 if a[j + 1 :] else 1
                if ch in CURL_VALUE_SHORT:
                    break  # the rest of the cluster is this option's value
        i += 1
    if uploads or method.upper() not in ("GET", "HEAD"):
        return deny(
            "bash.exfiltration",
            f"{program} with upload flags, an options file or a non-GET method can exfiltrate data",
        )
    return ALLOW


def _dangerous_host_path(source: str) -> bool:
    """A bind-mount source that hands the container the host (root, system dirs, sockets)."""
    if _RUNTIME_SOCKET.search(source):
        return True
    norm = posixpath.normpath(re.sub(r"^/+", "/", source)) if source else ""
    return norm in HOST_MOUNT_EXACT or any(
        norm == tree or norm.startswith(tree + "/") for tree in HOST_MOUNT_TREES
    )


def _mount_sources(flag: str, value: str) -> list[str]:
    if flag == "--mount":
        pairs = [kv.split("=", 1) for kv in value.split(",") if "=" in kv]
        return [v for k, v in pairs if k.strip() in ("source", "src")]
    return [value.split(":", 1)[0]]  # -v SRC:DST[:opts]


def _docker_flags(args: list[str]) -> list[tuple[str, str]]:
    """(flag, value) pairs for the options the checks care about, in every spelling:
    ``--flag value``, ``--flag=value`` and attached short forms (``-v/:/host``, ``-Htcp://x``)."""
    pairs: list[tuple[str, str]] = []
    i = 0
    while i < len(args):
        a = args[i]
        name, eq, value = a.partition("=")
        if a.startswith("--") and name in DOCKER_VALUE_FLAGS | DOCKER_GLOBAL_VALUE_FLAGS:
            pairs.append((name, value if eq else (args[i + 1] if i + 1 < len(args) else "")))
            i += 0 if eq else 1
        elif a.startswith("--"):
            pairs.append((name, value))
        elif a.startswith("-") and len(a) > 1:
            # A short cluster such as ``-itv /:/host``: the first value-taking letter ends it.
            for j, ch in enumerate(a[1:], start=1):
                if f"-{ch}" in DOCKER_VALUE_FLAGS | DOCKER_GLOBAL_VALUE_FLAGS:
                    attached = a[j + 1 :].lstrip("=")
                    pairs.append((f"-{ch}", attached or (args[i + 1] if i + 1 < len(args) else "")))
                    i += 0 if attached else 1
                    break
        i += 1
    return pairs


def _check_docker(args: list[str]) -> Decision:
    sub, rest = _subcommand(args, DOCKER_GLOBAL_VALUE_FLAGS)
    global_args = args[: len(args) - len(rest) - (1 if sub else 0)]
    for flag, _value in _docker_flags(global_args):
        if flag in ("-H", "--host", "--context", "-c", "--url", "--connection", "--identity"):
            return deny(
                "bash.docker-remote",
                f"{flag} points the container CLI at another daemon; only the local one is allowed",
            )
    if "--remote" in global_args or "-r" in global_args:
        return deny("bash.docker-remote", "remote container engines are out of scope")
    if sub == "prune" or rest[:1] == ["prune"]:
        return deny(
            "bash.docker-destructive",
            "prune deletes images, volumes and networks the repo did not create",
        )
    if any(_RUNTIME_SOCKET.search(a) for a in args):
        return deny("bash.docker-privileged", "the container runtime socket hands over the host")
    for flag, value in _docker_flags(rest):
        low = value.lower()
        if flag == "--privileged" or flag == "--cap-add" or flag.startswith("--device"):
            return deny(
                "bash.docker-privileged",
                f"{flag} grants host-level capabilities or devices; containers stay unprivileged",
            )
        if flag in DOCKER_HOST_NAMESPACES and (low == "host" or low.startswith("container:")):
            return deny(
                "bash.docker-privileged", "sharing a host namespace escapes container isolation"
            )
        if flag == "--security-opt" and any(
            marker in low for marker in ("unconfined", "label=disable", "label:disable")
        ):
            return deny("bash.docker-privileged", "disabling seccomp/AppArmor/SELinux is blocked")
        if flag in ("-v", "--volume", "--mount") and any(
            _dangerous_host_path(src) for src in _mount_sources(flag, value)
        ):
            return deny(
                "bash.docker-privileged",
                "mounting the host root, system directories or a runtime socket hands over "
                "the host",
            )
    return ALLOW


def _env_runs_command(args: list[str]) -> bool:
    return any(not a.startswith("-") and not _ASSIGNMENT.match(a) for a in args)


def _is_recursive_on_root(args: list[str]) -> bool:
    recursive = any(
        a == "--recursive" or (a.startswith("-") and not a.startswith("--") and "R" in a)
        for a in args
    )
    return recursive and any(a in ("/", "/*", "~", "~/") for a in args)


def _check_inline_code(args: list[str]) -> Decision:
    for i, a in enumerate(args):
        if (
            a in ("-c", "-e", "-E", "-p", "--eval")
            and i + 1 < len(args)
            and _INLINE_DANGER.search(args[i + 1])
        ):
            return _inline_denial()
    return ALLOW
