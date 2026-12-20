"""Path confinement for the MCP server: the security core of the optional extra.

These tests need neither the MCP SDK nor any pgctl module.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from pgctl_mcp import confine
from pgctl_mcp.confine import ConfinementError, Root

SYMLINKS = pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")


@pytest.fixture
def tree(tmp_path: Path) -> tuple[Path, Path]:
    """A root with content, and a sibling directory that shares the root's name as a prefix."""
    root = tmp_path / "data"
    (root / "svc" / "k8s").mkdir(parents=True)
    (root / "svc" / "service.yaml").write_text("kind: Service\n")
    (root / "svc" / "k8s" / "deploy.yaml").write_text("kind: Deployment\n")
    evil = tmp_path / "data-evil"
    evil.mkdir()
    (evil / "secret.txt").write_text("outside")
    return root.resolve(), evil.resolve()


@pytest.mark.parametrize("arg", ["svc", "svc/k8s", "./svc", "svc/../svc", "svc/k8s/.."])
def test_resolve_accepts_paths_inside_the_root(tree: tuple[Path, Path], arg: str) -> None:
    root = Root(str(tree[0]))
    assert root.contains(root.resolve(arg))


def test_resolve_accepts_absolute_path_inside_the_root(tree: tuple[Path, Path]) -> None:
    root = Root(str(tree[0]))
    inside = str(tree[0] / "svc" / "service.yaml")
    assert root.resolve(inside) == inside


@pytest.mark.parametrize(
    "arg",
    [
        "..",
        "../data-evil",
        "../data-evil/secret.txt",
        "svc/../../data-evil",
        "svc/k8s/../../../",
        "/etc/passwd",
        "/",
        "~",
        "~/.ssh",
        "//etc/passwd",
    ],
)
def test_resolve_rejects_traversal_and_absolute_escapes(tree: tuple[Path, Path], arg: str) -> None:
    with pytest.raises(ConfinementError, match="outside"):
        Root(str(tree[0])).resolve(arg)


def test_prefix_sibling_is_not_inside_the_root(tree: tuple[Path, Path]) -> None:
    """``/x/data`` must not admit ``/x/data-evil``: containment is by path component."""
    root_dir, evil = tree
    assert str(evil).startswith(str(root_dir))
    with pytest.raises(ConfinementError):
        Root(str(root_dir)).resolve(str(evil / "secret.txt"))


@pytest.mark.parametrize(
    "arg", ["", "   ", "a\x00b", "a" * (confine.MAX_PATH_CHARS + 1), None, 7, ["x"]]
)
def test_resolve_rejects_malformed_arguments(tree: tuple[Path, Path], arg: object) -> None:
    with pytest.raises(ConfinementError):
        Root(str(tree[0])).resolve(arg)  # type: ignore[arg-type]


@SYMLINKS
def test_symlink_to_outside_file_is_rejected(tree: tuple[Path, Path]) -> None:
    root_dir, evil = tree
    (root_dir / "svc" / "link.txt").symlink_to(evil / "secret.txt")
    with pytest.raises(ConfinementError, match="outside"):
        Root(str(root_dir)).resolve("svc/link.txt")


@SYMLINKS
def test_symlinked_directory_escape_is_rejected_even_with_dotdot_tricks(
    tree: tuple[Path, Path],
) -> None:
    root_dir, evil = tree
    (root_dir / "out").symlink_to(evil, target_is_directory=True)
    root = Root(str(root_dir))
    for arg in ("out", "out/secret.txt", "svc/../out/secret.txt"):
        with pytest.raises(ConfinementError):
            root.resolve(arg)


@SYMLINKS
def test_symlink_that_stays_inside_is_allowed(tree: tuple[Path, Path]) -> None:
    root_dir, _ = tree
    (root_dir / "alias").symlink_to(root_dir / "svc", target_is_directory=True)
    assert Root(str(root_dir)).resolve("alias/service.yaml").endswith("svc/service.yaml")


@SYMLINKS
def test_tree_with_an_escaping_symlink_is_refused_as_a_whole(tree: tuple[Path, Path]) -> None:
    """The engine walks directories itself, so a hidden exit door must fail the request."""
    root_dir, evil = tree
    (root_dir / "svc" / "k8s" / "innocent.yaml").symlink_to(evil / "secret.txt")
    with pytest.raises(ConfinementError, match="symlink"):
        Root(str(root_dir)).resolve_dir("svc")


@SYMLINKS
def test_tree_with_dangling_or_internal_symlinks_is_fine(tree: tuple[Path, Path]) -> None:
    root_dir, _ = tree
    (root_dir / "svc" / "internal.yaml").symlink_to(root_dir / "svc" / "service.yaml")
    assert Root(str(root_dir)).resolve_dir("svc")


def test_resolve_dir_and_file_enforce_the_expected_type(tree: tuple[Path, Path]) -> None:
    root = Root(str(tree[0]))
    with pytest.raises(ConfinementError, match="not a directory"):
        root.resolve_dir("svc/service.yaml")
    with pytest.raises(ConfinementError, match="not a regular file"):
        root.resolve_file("svc")
    with pytest.raises(ConfinementError, match="not a regular file"):
        root.resolve_file("svc/missing.yaml")


def test_tree_caps_on_file_count_and_bytes(tree: tuple[Path, Path], monkeypatch) -> None:
    root = Root(str(tree[0]))
    monkeypatch.setattr(confine, "MAX_TREE_FILES", 1)
    with pytest.raises(ConfinementError, match="more than 1 files"):
        root.resolve_dir("svc")
    monkeypatch.setattr(confine, "MAX_TREE_FILES", 100)
    monkeypatch.setattr(confine, "MAX_TREE_BYTES", 5)
    with pytest.raises(ConfinementError, match="larger than 5 bytes"):
        root.resolve_dir("svc")


def test_file_size_cap_and_utf8_requirement(tree: tuple[Path, Path]) -> None:
    root_dir, _ = tree
    (root_dir / "big.txt").write_text("x" * 100)
    (root_dir / "bin.dat").write_bytes(b"\xff\xfe\x00\x01")
    root = Root(str(root_dir))
    with pytest.raises(ConfinementError, match="larger than"):
        root.resolve_file("big.txt", max_bytes=10)
    with pytest.raises(ConfinementError, match="UTF-8"):
        root.read_text("bin.dat")
    assert root.read_text("big.txt") == "x" * 100


def test_error_messages_do_not_leak_resolved_targets(tree: tuple[Path, Path]) -> None:
    with pytest.raises(ConfinementError) as info:
        Root(str(tree[0])).resolve("../data-evil/secret.txt")
    assert "data-evil" not in str(info.value)


def test_root_selection_precedence_and_refusals(
    tree: tuple[Path, Path], tmp_path: Path, monkeypatch
) -> None:
    root_dir, _ = tree
    monkeypatch.setenv(confine.ROOT_ENV, str(root_dir))
    assert Root.from_env().path == str(root_dir)
    explicit = tmp_path / "other"
    explicit.mkdir()
    assert Root.from_env(str(explicit)).path == str(explicit.resolve())
    monkeypatch.delenv(confine.ROOT_ENV)
    monkeypatch.chdir(root_dir)
    assert Root.from_env().path == str(root_dir)
    with pytest.raises(ConfinementError, match="not a directory"):
        Root.from_env(str(tmp_path / "missing"))
    with pytest.raises(ConfinementError, match="filesystem root"):
        Root.from_env(os.path.abspath(os.sep))
