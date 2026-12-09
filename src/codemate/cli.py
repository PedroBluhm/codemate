"""Command-line entry point for codemate."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from codemate import __version__
from codemate.config import ConfigError
from codemate.review import ReviewOptions, review
from codemate.scope.git import ScopeError

COMMANDS = ("review", "findings", "show", "annotate", "add-finding", "render")


def _phases(text: str) -> set[int]:
    try:
        return {int(part) for part in text.split(",")}
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid phase list: {text!r}") from None


def _add_review_args(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--repo", type=Path, default=Path.cwd())
    sub.add_argument("--base", default=None)
    sub.add_argument("--all", dest="all_files", action="store_true")
    sub.add_argument("--phases", type=_phases, default=None)
    sub.add_argument("--jobs", type=int, default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codemate")
    parser.add_argument("--version", action="version", version=f"codemate {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        sub = subparsers.add_parser(name)
        if name == "review":
            _add_review_args(sub)
    return parser


def _run_review(args: argparse.Namespace) -> int:
    opts = ReviewOptions(args.base, args.all_files, args.phases, args.jobs)
    try:
        handle = review(args.repo.resolve(), opts)
    except (ScopeError, ConfigError) as e:
        print(e, file=sys.stderr)
        return 2
    print(handle.dir.resolve())
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "review":
        return _run_review(args)
    raise NotImplementedError(f"command {args.command!r} is not implemented yet")
