"""Every subcommand's --help must render.

argparse %-formats help strings, so a bare '%' in one crashes --help with a ValueError.
"""

import argparse

from pgctl import cli


def _command_paths(parser: argparse.ArgumentParser, prefix: tuple[str, ...] = ()):
    for action in parser._actions:  # noqa: SLF001 - argparse exposes no public subparser listing
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            for name, sub in action.choices.items():
                yield (*prefix, name)
                yield from _command_paths(sub, (*prefix, name))


def _help_exit_code(path: tuple[str, ...]) -> int:
    try:
        return cli.main([*path, "--help"])
    except SystemExit as exc:  # argparse exits after printing help
        return int(exc.code or 0)


def test_every_command_help_renders(capsys):
    paths = [(), *_command_paths(cli.build_parser())]
    assert len(paths) > 8
    for path in paths:
        assert _help_exit_code(path) == 0, path
    assert "Traceback" not in capsys.readouterr().err
