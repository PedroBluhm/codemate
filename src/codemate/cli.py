"""Command-line entry point for codemate."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from codemate import __version__
from codemate.bundle import UnknownFinding, all_findings, context_bundle
from codemate.config import ConfigError, load_config
from codemate.model import (
    AGENT_RULES,
    RULES,
    Annotation,
    Evidence,
    Finding,
    Location,
    Severity,
    finding_id,
    sort_key,
)
from codemate.render import render_reports
from codemate.review import ReviewOptions, review
from codemate.scope.git import ChangeSet, ScopeError, classify, repo_toplevel
from codemate.store import RunHandle, RunNotFound, RunStore

COMMANDS = ("review", "findings", "show", "annotate", "add-finding", "render")


def _phases(text: str) -> set[int]:
    try:
        return {int(part) for part in text.split(",")}
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid phase list: {text!r}") from None


def _jobs(text: str) -> int:
    try:
        jobs = int(text)
    except ValueError:
        jobs = 0
    if jobs < 1:
        raise argparse.ArgumentTypeError(f"invalid job count: {text!r} (expected 1 or more)")
    return jobs


def _add_review_args(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--repo", type=Path, default=Path.cwd())
    sub.add_argument("--base", default=None)
    sub.add_argument("--all", dest="all_files", action="store_true")
    sub.add_argument("--phases", type=_phases, default=None)
    sub.add_argument("--jobs", type=_jobs, default=None)


_SEVERITIES = [str(s) for s in Severity]
_SEVERITY_RANK = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}


class CommandError(Exception):
    """A user-facing failure: message to stderr, exit 2."""


def _add_run_args(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--repo", type=Path, default=Path.cwd())
    sub.add_argument("--run", default="latest")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codemate")
    parser.add_argument("--version", action="version", version=f"codemate {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        sub = subparsers.add_parser(name)
        if name == "review":
            _add_review_args(sub)
            continue
        _add_run_args(sub)
        if name == "findings":
            sub.add_argument("--pending", action="store_true")
            sub.add_argument("--min-severity", choices=_SEVERITIES, default=None)
        elif name == "show":
            sub.add_argument("id")
        elif name == "annotate":
            sub.add_argument("id")
            sub.add_argument("--verdict", required=True, choices=["relevant", "noise"])
            sub.add_argument("--why", required=True)
            sub.add_argument("--fix", default=None)
            sub.add_argument("--severity", choices=_SEVERITIES, default=None)
            sub.add_argument("--location", default=None)
        elif name == "add-finding":
            sub.add_argument("--rule", required=True)
            sub.add_argument("--file", required=True)
            sub.add_argument("--line", type=int, required=True)
            sub.add_argument("--end-line", type=int, default=None)
            sub.add_argument("--title", required=True)
            sub.add_argument("--why", required=True)
            sub.add_argument("--fix", required=True)
            sub.add_argument("--severity", choices=_SEVERITIES, default=None)
    return parser


def _run_review(args: argparse.Namespace) -> int:
    opts = ReviewOptions(args.base, args.all_files, args.phases, args.jobs)
    try:
        handle = review(args.repo, opts)
    except (ScopeError, ConfigError) as e:
        print(e, file=sys.stderr)
        return 2
    print(handle.dir.resolve())
    return 0


def _repo_relative(repo: Path, file: str) -> str:
    """Normalize ``file`` to a repo-relative POSIX path; reject anything outside the repo."""
    text = file.replace("\\", "/")
    path = Path(text)
    full = path if path.is_absolute() or PurePosixPath(text).is_absolute() else repo / path
    try:
        rel = full.resolve().relative_to(repo.resolve())
    except ValueError:
        raise CommandError(f"file is outside the repo: {file}") from None
    return rel.as_posix()


def _open_run(args: argparse.Namespace) -> tuple[Path, RunHandle]:
    repo = args.repo
    try:
        return repo, RunStore(repo).resolve(args.run)
    except RunNotFound:
        raise CommandError(f"no run found: {args.run}") from None


def _max_annotations(repo: Path) -> int:
    try:
        return load_config(repo, {}, os.environ).max_annotations
    except ConfigError as e:
        raise CommandError(str(e)) from None


def _cmd_findings(args: argparse.Namespace) -> int:
    repo, handle = _open_run(args)
    findings = sorted(all_findings(handle), key=lambda f: (sort_key(f), f.rule, f.id))
    if args.min_severity:
        cutoff = _SEVERITY_RANK[Severity(args.min_severity)]
        findings = [f for f in findings if _SEVERITY_RANK[f.severity] <= cutoff]
    footer = None
    if args.pending:
        annotations = handle.read_annotations()
        pending = [f for f in findings if f.origin != "agent" and f.id not in annotations]
        budget_max = _max_annotations(repo)
        remaining = max(0, budget_max - len(annotations))
        findings = pending[:remaining]
        beyond = len(pending) - len(findings)
        if remaining == 0:
            footer = f"# annotation budget used up ({budget_max})"
        elif beyond:
            footer = f"# {len(findings)} pending shown, {beyond} more beyond the annotation budget"
        else:
            footer = f"# {len(findings)} pending"
    for f in findings:
        print(f"{f.id}  {f.severity}  {f.scope}  {f.location.file}:{f.location.start_line}  {f.title}")
    if footer:
        print(footer)
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    repo, handle = _open_run(args)
    try:
        print(context_bundle(handle, repo, args.id))
    except UnknownFinding:
        raise CommandError(f"unknown finding {args.id}") from None
    return 0


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _parse_location(repo: Path, text: str) -> Location:
    file, sep, line = text.rpartition(":")
    if not sep or not file:
        raise CommandError(f"invalid --location {text!r}: expected FILE:LINE")
    try:
        n = int(line)
    except ValueError:
        raise CommandError(f"invalid --location {text!r}: line must be an integer") from None
    return Location(_repo_relative(repo, file), n, n)


def _cmd_annotate(args: argparse.Namespace) -> int:
    repo, handle = _open_run(args)
    if args.id not in {f.id for f in all_findings(handle)}:
        raise CommandError(f"unknown finding {args.id}")
    if args.verdict == "relevant" and not args.fix:
        raise CommandError("--fix is required when --verdict is relevant")
    handle.append_annotation(
        Annotation(
            finding_id=args.id,
            verdict=args.verdict,
            why=args.why,
            fix=args.fix,
            severity_override=Severity(args.severity) if args.severity else None,
            location_override=_parse_location(repo, args.location) if args.location else None,
            created_at=_now(),
        )
    )
    return 0


def _cmd_add_finding(args: argparse.Namespace) -> int:
    repo, handle = _open_run(args)
    if args.rule not in AGENT_RULES:
        raise CommandError(f"rule {args.rule} cannot be added by the agent; use one of {', '.join(sorted(AGENT_RULES))}")
    file = _repo_relative(repo, args.file)
    if not (repo / file).is_file():
        raise CommandError(f"file not found in repo: {file}")
    if args.line < 1 or (args.end_line is not None and args.end_line < 1):
        raise CommandError("--line and --end-line must be 1 or greater")
    end = args.end_line if args.end_line is not None else args.line
    if end < args.line:
        raise CommandError("--end-line must not be before --line")
    title = " ".join(args.title.split())  # `findings` prints one line per finding
    spec = RULES[args.rule]
    severity = Severity(args.severity) if args.severity else spec.default_severity
    location = Location(file, args.line, end)
    changes = ChangeSet.from_dict(handle.read_json("changes.json"))
    fid = finding_id(args.rule, file, args.line, title)
    handle.append_agent_finding(
        Finding(
            id=fid,
            phase=spec.phase,
            rule=args.rule,
            severity=severity,
            language=None,
            location=location,
            scope=classify(location, changes),
            title=title,
            message=args.why,
            evidence=Evidence("agent", None, {}),
            origin="agent",
        )
    )
    handle.append_annotation(
        Annotation(finding_id=fid, verdict="relevant", why=args.why, fix=args.fix, created_at=_now())
    )
    print(fid)
    return 0


def _cmd_render(args: argparse.Namespace) -> int:
    _, handle = _open_run(args)
    md, html = render_reports(handle)
    print(md.resolve())
    print(html.resolve())
    return 0


_HANDLERS = {
    "findings": _cmd_findings,
    "show": _cmd_show,
    "annotate": _cmd_annotate,
    "add-finding": _cmd_add_finding,
    "render": _cmd_render,
}


def _utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def main(argv: Sequence[str] | None = None) -> int:
    _utf8_streams()
    args = build_parser().parse_args(argv)
    try:
        # git reports paths from the top level; a subdirectory --repo would see none of them.
        args.repo = repo_toplevel(args.repo)
    except ScopeError as e:
        print(e, file=sys.stderr)
        return 2
    if args.command == "review":
        return _run_review(args)
    try:
        return _HANDLERS[args.command](args)
    except CommandError as e:
        print(e, file=sys.stderr)
        return 2
