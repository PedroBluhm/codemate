"""Command-line entry point for codemate."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from codemate import __version__

COMMANDS = ("review", "findings", "show", "annotate", "add-finding", "render")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codemate")
    parser.add_argument("--version", action="version", version=f"codemate {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        subparsers.add_parser(name)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    raise NotImplementedError(f"command {args.command!r} is not implemented yet")
