"""Minimal, conservative shell-text decomposition for the Bash guard (stdlib only).

This is *not* a shell parser.  It extracts just enough structure (heredoc bodies,
command substitutions, pipeline segments, tokens) for policy rules to look at each
command the shell would run.  Where the text is ambiguous the helpers prefer the
interpretation that exposes more commands to the rules, because a false block costs a
retry while a false allow defeats the guard.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

SHELL_PROGRAMS = re.compile(r"^\s*(?:sudo\s+)?(?:\S*/)?(?:ba|z|da|k|a)?sh\b")
CODE_PROGRAMS = re.compile(r"^\s*(?:sudo\s+)?(?:\S*/)?(?:python[0-9.]*|perl|ruby|node|php)\b")
_HEREDOC = re.compile(r"(?<!<)<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")
_REDIRECT = re.compile(r"^(?:\d*|&)(?:>>?|<)(?P<target>.*)$")
_SEPARATORS = ("&&", "||", "|&", ";", "|", "&", "\n")


@dataclass
class Heredocs:
    """Result of removing heredoc bodies from a script."""

    text: str
    shell_bodies: list[str] = field(default_factory=list)
    code_bodies: list[str] = field(default_factory=list)


def strip_heredocs(script: str) -> Heredocs:
    """Remove heredoc bodies so prose in them is not mistaken for commands.

    A body fed to a shell is returned in ``shell_bodies`` (it *is* executed); a body fed
    to python/perl/ruby/node goes to ``code_bodies``; anything else (``cat <<EOF`` for a
    commit message or a file) is data and is dropped.
    """
    out: list[str] = []
    result = Heredocs(text="")
    pending: list[tuple[str, bool, str]] = []  # (delimiter, strip_tabs, kind)
    body: list[str] = []
    for line in script.split("\n"):
        if pending:
            delim, strip_tabs, kind = pending[0]
            candidate = line.lstrip("\t") if strip_tabs else line
            if candidate == delim:
                pending.pop(0)
                text = "\n".join(body)
                if kind == "shell":
                    result.shell_bodies.append(text)
                elif kind == "code":
                    result.code_bodies.append(text)
                body = []
            else:
                body.append(line)
            continue
        out.append(line)
        for match in _HEREDOC.finditer(line):
            kind = "data"
            if SHELL_PROGRAMS.match(line):
                kind = "shell"
            elif CODE_PROGRAMS.match(line):
                kind = "code"
            pending.append((match.group(3), match.group(1) == "-", kind))
    if pending and body:
        # Unterminated heredoc: the shell would still feed the rest to the command.
        kind = pending[0][2]
        if kind == "shell":
            result.shell_bodies.append("\n".join(body))
        elif kind == "code":
            result.code_bodies.append("\n".join(body))
    result.text = "\n".join(out)
    return result


def command_substitutions(script: str) -> list[str]:
    """Bodies of ``$(...)``, ``<(...)``, ``>(...)`` and backtick substitutions.

    Single-quoted text is skipped (the shell does not expand it); double-quoted text is
    scanned because the shell does.  Nesting is handled by parenthesis counting.
    """
    found: list[str] = []
    i, n = 0, len(script)
    in_single = False
    while i < n:
        ch = script[i]
        if in_single:
            in_single = ch != "'"
        elif ch == "\\":
            i += 1
        elif ch == "'":
            in_single = True
        elif ch in "$<>" and script[i + 1 : i + 2] == "(":
            end = _matching_paren(script, i + 1)
            found.append(script[i + 2 : end])
            # Do not skip the body: nested substitutions inside it are found by the
            # recursive analysis of ``found`` entries, and scanning on keeps quoting sane.
        elif ch == "`":
            end = script.find("`", i + 1)
            end = n if end == -1 else end
            found.append(script[i + 1 : end])
            i = end
        i += 1
    return found


def _matching_paren(text: str, open_idx: int) -> int:
    depth = 0
    for j in range(open_idx, len(text)):
        if text[j] == "(":
            depth += 1
        elif text[j] == ")":
            depth -= 1
            if depth == 0:
                return j
    return len(text)


@dataclass(frozen=True)
class Segment:
    """One simple command and the separator that preceded it."""

    text: str
    # "" for the first segment, else one of ; && || | |& & newline, "(" (first command of a
    # subshell) or ")" (first command after a group or a case pattern).
    sep: str
    piped: bool = False  # stdin comes from a pipe, directly or inherited from an enclosing group
    procsub: bool = False  # an unquoted ``<(`` / ``>(`` appears in this command
    pattern: bool = False  # a ``case`` pattern (the text before a stray ``)``), not a command


_PIPES = ("|", "|&")


def split_segments(script: str) -> list[Segment]:
    """Split on unquoted shell separators and grouping parentheses.

    ``(cmd)`` and ``(cmd; cmd)`` subshells are split into their commands so each is judged;
    ``$(...)``, ``<(...)`` and ``>(...)`` stay inside their segment (``command_substitutions``
    analyses those bodies separately).  A ``)`` with no open ``(`` can only be the end of a
    ``case`` pattern, so the text before it is marked as a pattern rather than a command.
    Reserved words (``if``, ``then``, ``{`` ...) are not interpreted here; the policy strips
    them from the front of each segment.
    """
    segments: list[Segment] = []
    buf: list[str] = []
    sep = ""
    quote = ""
    stack: list[str] = []  # "sub" for $( <( >( and anything nested in them, "group" for a bare (
    inherited: list[bool] = []  # per open group: does its stdin come from a pipe?
    procsub = False

    def flush(next_sep: str, *, pattern: bool = False) -> None:
        nonlocal buf, sep, procsub
        piped = sep in _PIPES or any(inherited)
        segments.append(Segment("".join(buf), sep, piped, procsub, pattern))
        buf, sep, procsub = [], next_sep, False

    i, n = 0, len(script)
    while i < n:
        ch = script[i]
        in_sub = bool(stack) and stack[-1] == "sub"
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(script[i + 1])
                i += 1
            elif ch == quote:
                quote = ""
        elif ch == "\\" and i + 1 < n:
            buf.append(ch + script[i + 1])
            i += 1
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == "(":
            prev = script[i - 1] if i else ""
            if in_sub or prev in ("$", "<", ">"):
                procsub = procsub or (not in_sub and prev in ("<", ">"))
                stack.append("sub")
                buf.append(ch)
            else:
                group_piped = sep in _PIPES or any(inherited)
                flush("(")
                stack.append("group")
                inherited.append(group_piped)
        elif ch == ")":
            if stack and stack[-1] == "sub":
                stack.pop()
                buf.append(ch)
            elif stack:
                flush(")")
                stack.pop()
                inherited.pop()
            else:
                flush(")", pattern=True)
        elif not in_sub and (op := next((s for s in _SEPARATORS if script.startswith(s, i)), "")):
            # ``>&`` / ``&>`` / ``2>&1`` are redirections, not background operators.
            prev = script[i - 1] if i else ""
            if op == "&" and (prev in "<>&" or script[i + 1 : i + 2] == ">"):
                buf.append(ch)
            else:
                flush(op)
                i += len(op) - 1
        else:
            buf.append(ch)
        i += 1
    flush("")
    return [s for s in segments if s.text.strip()]


@dataclass
class Parsed:
    """One simple command after tokenisation."""

    argv: list[str] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)  # input redirect targets
    writes: list[str] = field(default_factory=list)  # output redirect targets
    herestrings: list[str] = field(default_factory=list)  # ``<<<`` payloads


_FD_TARGET = re.compile(r"^(&?\d+|&?-)$")


def tokenize(segment: str) -> Parsed:
    """Tokens of one simple command, with redirections pulled out into side lists.

    ``shlex`` in POSIX mode undoes quoting and backslash escapes, so ``ter""raform`` and
    ``\\rm`` normalise to what the shell would execute.  ``<``/``>`` are treated as
    punctuation so ``echo a>b`` splits.  A redirect target stays in ``argv`` as well:
    over-exposing a token to the rules is safe, hiding one is not.  If quoting is
    unbalanced we fall back to whitespace splitting rather than raise.
    """
    try:
        lex = shlex.shlex(segment, posix=True, punctuation_chars="<>")
        lex.whitespace_split = True
        lex.commenters = ""
        raw = list(lex)
    except ValueError:
        raw = segment.split()
    parsed = Parsed()
    i = 0
    while i < len(raw):
        tok = raw[i]
        nxt = raw[i + 1] if i + 1 < len(raw) else ""
        if tok in ("<<", "<<-") or (tok == "<<" and nxt == "-"):
            i += 3 if nxt == "-" else 2  # operator + delimiter word (data)
            continue
        if tok == "<<<":
            if nxt:
                parsed.herestrings.append(nxt)
            i += 1
            continue
        if tok and set(tok) <= set("<>"):
            if nxt and not _FD_TARGET.match(nxt):
                (parsed.reads if tok == "<" else parsed.writes).append(nxt)
            i += 1
            continue
        parsed.argv.append(tok)
        i += 1
    return parsed
