"""Command-line entry point for codemate."""

from __future__ import annotations

import argparse
import math
import os
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from codemate import __version__
from codemate.bundle import UnknownFinding, all_findings, context_bundle
from codemate.config import ConfigError, load_config
from codemate.engine import run_state, spawn_engine
from codemate.model import (
    AGENT_RULES,
    RULES,
    Annotation,
    Evidence,
    Finding,
    Location,
    PhaseStatus,
    Severity,
    finding_id,
    sort_key,
)
from codemate.render import render_reports
from codemate.render.report import root_label
from codemate.review import (
    ReviewOptions,
    abandon_run,
    execute_review,
    load_prepared,
    prepare_review,
    review,
)
from codemate.scope.git import ChangeSet, ScopeError, classify, repo_toplevel
from codemate.store import RunHandle, RunNotFound, RunStore

COMMANDS = ("review", "status", "findings", "show", "annotate", "add-finding", "render")
# Started by ``review --detach`` in the background process; not part of the usage text.
_ENGINE = "_engine"

# ``findings --wait`` blocks at most this long: under the ten minutes an agent's shell call may take.
MAX_WAIT_S = 540.0
WAIT_POLL_S = 1.0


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


def _wait_seconds(value: str | float) -> float:
    """``--wait``'s seconds, clamped to [0, MAX_WAIT_S]."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = math.nan
    if math.isnan(seconds):
        raise argparse.ArgumentTypeError(f"invalid --wait seconds: {value!r}")
    return min(max(seconds, 0.0), MAX_WAIT_S)


def _add_review_args(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--repo", type=Path, default=Path.cwd())
    sub.add_argument("--base", default=None)
    sub.add_argument("--all", dest="all_files", action="store_true")
    sub.add_argument("--phases", type=_phases, default=None)
    sub.add_argument("--jobs", type=_jobs, default=None)
    sub.add_argument("--detach", action="store_true")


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
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="{" + ",".join(COMMANDS) + "}")
    for name in (*COMMANDS, _ENGINE):
        sub = subparsers.add_parser(name)
        if name == "review":
            _add_review_args(sub)
            continue
        _add_run_args(sub)
        if name == "findings":
            sub.add_argument("--pending", action="store_true")
            sub.add_argument("--min-severity", choices=_SEVERITIES, default=None)
            sub.add_argument("--wait", type=_wait_seconds, default=None, metavar="SECONDS")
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


def _abandon(repo: Path, run_id: str, what: str, error: Exception) -> int:
    """The engine never ran the run: say why on stderr, end the run with that reason, exit 1.

    When the run cannot even be read, it is left as it is: its stale heartbeat reads ``stopped``.
    """
    reason = " ".join(f"{what}: {type(error).__name__}: {error}".split())
    print(reason, file=sys.stderr)
    try:
        abandon_run(RunStore(repo).resolve(run_id), reason)
    except Exception as e:  # noqa: BLE001 - the reason is already reported; exit 1 either way
        print(f"could not end the run and render its report: {type(e).__name__}: {e}", file=sys.stderr)
    return 1


def _run_review(args: argparse.Namespace) -> int:
    opts = ReviewOptions(args.base, args.all_files, args.phases, args.jobs)
    try:
        handle = prepare_review(args.repo, opts).run if args.detach else review(args.repo, opts)
    except (ScopeError, ConfigError) as e:
        print(e, file=sys.stderr)
        return 2
    if args.detach:
        try:
            spawn_engine(args.repo, handle)
        except Exception as e:  # noqa: BLE001 - whatever stops the start, the run must end now
            return _abandon(args.repo, handle.dir.name, "the engine did not start", e)
    print(handle.dir.resolve())
    return 0


def _cmd_engine(args: argparse.Namespace) -> int:
    """The background half of ``review --detach``: run a prepared run's phases to the end."""
    try:
        # Beat first: loading the run (config, roots) can take long enough for prepare's beat to go stale.
        RunStore(args.repo).resolve(args.run).write_heartbeat(time.time())
        prepared = load_prepared(args.repo, args.run)
    except RunNotFound:
        raise CommandError(f"no run found: {args.run}") from None
    except Exception as e:  # noqa: BLE001 - whatever stops the load, the run must end now
        return _abandon(args.repo, args.run, "the engine could not load the run", e)
    execute_review(prepared)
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


def _listing(args: argparse.Namespace, repo: Path, handle: RunHandle) -> tuple[list[Finding], str | None, bool]:
    """What ``findings`` prints now: the findings, the ``--pending`` footer, and whether the budget is used up."""
    findings = sorted(all_findings(handle), key=lambda f: (sort_key(f), f.rule, f.id))
    if args.min_severity:
        cutoff = _SEVERITY_RANK[Severity(args.min_severity)]
        findings = [f for f in findings if _SEVERITY_RANK[f.severity] <= cutoff]
    if not args.pending:
        return findings, None, False
    annotations = handle.read_annotations()
    pending = [f for f in findings if f.origin != "agent" and f.id not in annotations]
    budget_max = _max_annotations(repo)
    remaining = max(0, budget_max - len(annotations))
    shown = pending[:remaining]
    beyond = len(pending) - len(shown)
    if remaining == 0:
        footer = f"# annotation budget used up ({budget_max})"
    elif beyond:
        footer = f"# {len(shown)} pending shown, {beyond} more beyond the annotation budget"
    else:
        footer = f"# {len(shown)} pending"
    return shown, footer, remaining == 0


_STATE_FOOTERS = {
    "running": "# run still going",
    "stopped": "# run stopped before it ended; see codemate status",
}


def _cmd_findings(args: argparse.Namespace) -> int:
    if args.wait is not None and not args.pending:
        raise CommandError("--wait needs --pending")
    repo, handle = _open_run(args)
    deadline = time.monotonic() + (args.wait or 0.0)
    while True:
        # The state is read before the findings: a run already seen ended has written all of them.
        state = run_state(handle, time.time()) if args.pending else None
        findings, footer, used_up = _listing(args, repo, handle)
        left = deadline - time.monotonic()
        if args.wait is None or findings or used_up or state != "running" or left <= 0:
            break
        time.sleep(min(WAIT_POLL_S, left))
    for f in findings:
        print(f"{f.id}  {f.severity}  {f.scope}  {f.location.file}:{f.location.start_line}  {f.title}")
    if footer:
        print(footer)
    if state in _STATE_FOOTERS:
        print(_STATE_FOOTERS[state])
    return 0


def _status_line(p: PhaseStatus) -> str:
    root = "-" if p.root is None else root_label({"path": p.root, "language": p.language})
    line = f"{p.phase}  {root}  {p.tool}  {p.status}"
    if p.batches is not None:
        line += f"  batches {p.batches.get('done', 0)}/{p.batches.get('total', 0)}"
        if p.batches.get("failed", 0) > 0:
            line += f", {p.batches['failed']} failed"
    if p.reason:
        line += "  " + " ".join(p.reason.split())  # one line per status
    return line


def _cmd_status(args: argparse.Namespace) -> int:
    _, handle = _open_run(args)
    state = run_state(handle, time.time())  # before the phases, so they are never older than the state
    info = handle.read_info()
    print(f"run {info.id}  {state}")
    for p in info.phases:
        print(_status_line(p))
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
    if n < 1:
        raise CommandError(f"invalid --location {text!r}: line must be 1 or greater")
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
    "status": _cmd_status,
    _ENGINE: _cmd_engine,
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
