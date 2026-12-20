"""Small, dependency-free helpers shared by the engine modules.

Everything that touches untrusted input (file reads, path handling, the dotted-path
mini language used by the rule DSL) lives here so the safety limits are defined once.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

# --- Limits applied to every piece of untrusted input -------------------------------
MAX_FILE_BYTES = 2 * 1024 * 1024  # one evidence file
MAX_DOCS_PER_FILE = 200  # YAML documents in a single file
MAX_DEPTH = 64  # nesting depth of a parsed document
MAX_NODES = 200_000  # total nodes visited per file; bounds alias ("billion laughs") expansion
MAX_FILES = 5_000  # files examined in one assessment
MAX_VALUE_CHARS = 4_096  # longest string a regex predicate will be applied to
MAX_EXCERPT_CHARS = 160

SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".terraform",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)


class MissingType:
    """Sentinel for "this path does not exist" (distinct from an explicit null)."""

    _instance: MissingType | None = None

    def __new__(cls) -> MissingType:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING = MissingType()


class _Wildcard:
    def __repr__(self) -> str:
        return "*"


WILDCARD = _Wildcard()
PathToken = str | int | _Wildcard
Path = tuple[Any, ...]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bounded(path: str, max_bytes: int = MAX_FILE_BYTES) -> bytes:
    """Read a file, refusing anything over ``max_bytes`` (checked before and while reading)."""
    info = os.stat(path)
    # Opening a FIFO or device blocks forever; only regular files are evidence.
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not a regular file")
    size = info.st_size
    if size > max_bytes:
        raise ValueError(f"file is {size} bytes, over the {max_bytes}-byte limit")
    with open(path, "rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"file is over the {max_bytes}-byte limit")
    return data


def is_within(child: str, root: str) -> bool:
    """True when the *resolved* ``child`` lives under the *resolved* ``root``."""
    real_child = os.path.realpath(child)
    real_root = os.path.realpath(root)
    try:
        return os.path.commonpath([real_child, real_root]) == real_root
    except ValueError:  # different drives on Windows
        return False


def posix_relpath(path: str, root: str) -> str:
    """Report paths relative to the assessed root, always with forward slashes."""
    rel = os.path.relpath(path, root)
    if rel.startswith(".."):
        # Outside the root (e.g. an explicit --service file): never leak absolute paths.
        rel = os.path.basename(path)
    return rel.replace(os.sep, "/")


def truncate(text: str, limit: int = MAX_EXCERPT_CHARS) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


# --- Dotted-path mini language ------------------------------------------------------


class PathSyntaxError(ValueError):
    """Raised for a malformed rule path expression."""


def parse_path(expr: str) -> tuple[PathToken, ...]:
    """Parse ``a.b[*].c["x.y"][0].*`` into tokens.

    ``*`` (bare or in brackets) fans out over list items or mapping values. Keys that
    contain dots or slashes are written in brackets: ``labels["app.kubernetes.io/name"]``.
    """
    tokens: list[PathToken] = []
    i, n = 0, len(expr)
    expecting_segment = True
    while i < n:
        ch = expr[i]
        if ch == "[":
            end = _bracket_end(expr, i)
            tokens.append(_bracket_token(expr[i + 1 : end]))
            i = end + 1
            expecting_segment = False
        elif ch == ".":
            if expecting_segment and tokens:
                raise PathSyntaxError(f"empty segment in path {expr!r}")
            i += 1
            expecting_segment = True
        else:
            j = i
            while j < n and expr[j] not in ".[":
                j += 1
            segment = expr[i:j]
            tokens.append(WILDCARD if segment == "*" else segment)
            i = j
            expecting_segment = False
    if expr and expr.endswith("."):
        raise PathSyntaxError(f"trailing '.' in path {expr!r}")
    return tuple(tokens)


def _bracket_end(expr: str, start: int) -> int:
    quote = ""
    for j in range(start + 1, len(expr)):
        ch = expr[j]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "]":
            return j
    raise PathSyntaxError(f"unterminated '[' in path {expr!r}")


def _bracket_token(inner: str) -> PathToken:
    if inner == "*":
        return WILDCARD
    if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in "\"'":
        return inner[1:-1]
    if inner.lstrip("-").isdigit():
        return int(inner)
    raise PathSyntaxError(f"bad bracket expression [{inner}]")


@dataclass(frozen=True)
class Match:
    """One branch of a path resolution.

    ``path`` is the deepest location that exists (used to find a source line);
    ``want`` is the full concrete path that was asked for (used for unknown-value checks).
    """

    path: Path
    value: Any
    want: Path = ()

    @property
    def missing(self) -> bool:
        return self.value is MISSING


def resolve(obj: Any, tokens: tuple[PathToken, ...], base: Path = ()) -> list[Match]:
    """Resolve ``tokens`` against ``obj``; never empty (a miss yields one ``MISSING`` match)."""
    out: list[Match] = []

    def miss(path: Path, idx: int) -> None:
        rest = tuple(t for t in tokens[idx:])
        want = path + tuple(t for t in _until_wildcard(rest))
        out.append(Match(path, MISSING, want))

    def walk(cur: Any, idx: int, path: Path) -> None:
        if idx == len(tokens):
            out.append(Match(path, cur, path))
            return
        tok = tokens[idx]
        if tok is WILDCARD:
            if isinstance(cur, dict) and cur:
                for key, val in cur.items():
                    walk(val, idx + 1, path + (key,))
            elif isinstance(cur, list) and cur:
                for pos, val in enumerate(cur):
                    walk(val, idx + 1, path + (pos,))
            else:
                miss(path, idx)
        elif isinstance(tok, int):
            if isinstance(cur, list) and -len(cur) <= tok < len(cur):
                walk(cur[tok], idx + 1, path + (tok % len(cur),))
            else:
                miss(path, idx)
        elif isinstance(cur, dict) and tok in cur:
            walk(cur[tok], idx + 1, path + (tok,))
        else:
            miss(path, idx)

    walk(obj, 0, base)
    return out


def _until_wildcard(rest: tuple[PathToken, ...]) -> Iterator[Any]:
    for tok in rest:
        if tok is WILDCARD:
            return
        yield tok


def dig(obj: Any, *keys: Any, default: Any = None) -> Any:
    """Safe nested lookup over dicts and lists; ``default`` when any step is missing."""
    cur = obj
    for key in keys:
        in_dict = isinstance(cur, dict) and key in cur
        in_list = isinstance(cur, list) and isinstance(key, int) and -len(cur) <= key < len(cur)
        if not (in_dict or in_list):
            return default
        cur = cur[key]
    return cur


def strict_equals(left: Any, right: Any) -> bool:
    """Equality that does not treat ``True == 1`` or ``False == 0`` as equal."""
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return bool(left == right)


def is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)
