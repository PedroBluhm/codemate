"""``codemate review``: scope, run every phase per project root, write the run and its report."""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from codemate.adapters import ADAPTERS
from codemate.config import Config, load_config
from codemate.coverage.findings import coverage_findings
from codemate.coverage.runner import run_coverage
from codemate.engine import Heartbeat
from codemate.exec import CommandExecutor, SubprocessExecutor
from codemate.model import PhaseStatus, RunInfo
from codemate.mutation.pipeline import run_mutation
from codemate.phases.base import PhaseContext, PhaseOutcome
from codemate.phases.duplication import run_jscpd
from codemate.phases.lint import run_lint
from codemate.phases.lizard_metrics import (
    FunctionMetrics,
    analyze_functions,
    run_lizard,
)
from codemate.render.report import render_reports
from codemate.scope.git import ChangeSet, collect_changes
from codemate.scope.roots import RootFiles, RootsResult, find_roots
from codemate.store import RunHandle, RunStore

_PLACEHOLDERS = {5: "N+1 arrives in M6"}
# (phase, root path, root language, tool): one status in run.json.
_Key = tuple[int, str | None, str | None, str]
# The statuses a unit of work settles, and the work.
_Task = tuple[list[_Key], Callable[[], Iterable[PhaseOutcome]]]
# Phase 2 is the agent's triage of phase 1's surviving mutants: one status for the whole run.
_AGENT: _Key = (2, None, None, "agent")
_FINAL = frozenset({"ran", "skipped", "failed"})


@dataclass
class ReviewOptions:
    base: str | None = None
    all_files: bool = False
    phases: set[int] | None = None
    jobs: int | None = None


def _status(key: _Key, status: str, reason: str | None = None) -> PhaseStatus:
    phase, root, language, tool = key
    return PhaseStatus(phase, root, tool, status, reason, language=language)  # type: ignore[arg-type]


def _key(status: PhaseStatus) -> _Key:
    return (status.phase, status.root, status.language, status.tool)


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


def _root_tasks(ctx: PhaseContext, rf: RootFiles) -> list[_Task]:
    """The work for one root, in phase order; each task names the statuses it settles."""
    root = rf.root

    def key(phase: int, tool: str) -> _Key:
        return (phase, root.path, root.language, tool)

    adapter = ADAPTERS[root.language]
    return [
        ([key(0, "lizard"), key(3, "lizard")], lambda: run_lizard(ctx, rf)),
        ([key(3, "jscpd")], lambda: [run_jscpd(ctx, rf)]),
        ([key(4, "coverage"), key(1, adapter.mutator.tool)], lambda: _coverage_and_mutation(ctx, rf)),
        ([key(4, adapter.linter.tool)], lambda: [run_lint(ctx, rf)]),
    ]


class _Recorder:
    """Thread-safe sink that turns phase results into statuses and findings in the run.

    A finding id is written once: roots sharing a directory both run jscpd over it. A finding of a
    disabled phase is dropped, wherever it comes from (phase 1 also yields phase 4's CM-COV).
    """

    def __init__(self, run: RunHandle, enabled: set[int]) -> None:
        self.run = run
        self.enabled = enabled
        self._seen: set[str] = set()
        self._lock = threading.Lock()

    def record(self, outcome: PhaseOutcome) -> None:
        with self._lock:
            fresh = [f for f in outcome.findings if f.phase in self.enabled and f.id not in self._seen]
            self._seen.update(f.id for f in fresh)
        self.run.append_findings(fresh)
        self.run.append_dismissed(outcome.dismissed)
        self.run.update_phase(outcome.status)

    def guarded(self, keys: list[_Key], fn: Callable[[], Iterable[PhaseOutcome]]) -> None:
        """Run ``fn`` and record its outcomes; any error fails the statuses not yet final."""
        live = [k for k in keys if k[0] in self.enabled]
        settled: set[_Key] = set()
        try:
            for key in live:
                self.run.update_phase(_status(key, "running"))
            for outcome in fn():
                if outcome.status.phase in self.enabled:
                    self.record(outcome)
                    if outcome.status.status in _FINAL:
                        settled.add(_key(outcome.status))
        except Exception as e:  # noqa: BLE001 - a phase must never stop the others
            for key in live:
                if key not in settled:
                    self.run.update_phase(_status(key, "failed", _describe(e)))


def _coverage_and_mutation(ctx: PhaseContext, rf: RootFiles) -> Iterator[PhaseOutcome]:
    """Phase 4's coverage run, then phase 1 on its test map: mutation runs only what covers each line."""
    root = rf.root
    adapter = ADAPTERS[root.language]
    result = run_coverage(ctx, root)
    findings = []
    if result.status.status == "ran":
        tests = set(result.test_files)  # with any file only the [tests] override names
        source = [f for f in rf.files if not adapter.is_test_file(f) and f not in tests]
        functions: dict[str, list[FunctionMetrics]] = {}
        if ctx.changes.mode == "all":
            functions = analyze_functions(ctx.repo, source)
        findings = coverage_findings(
            result.coverage, ctx.changes, source, functions,
            ctx.config.thresholds, root.language,
        )  # fmt: skip
    yield PhaseOutcome(result.status, findings)
    if 1 in ctx.config.phases_enabled:
        yield from run_mutation(ctx, rf, result, [f.location for f in findings if f.rule == "CM-COV"])


def _resolve_jobs(opts: ReviewOptions, config: Config) -> int:
    return opts.jobs or config.jobs or os.cpu_count() or 1


def _register(run: RunHandle, info: RunInfo, tasks: list[_Task], found: RootsResult, enabled: set[int]) -> None:
    """Write every status up front: disabled ones are final, the rest start pending."""
    registry: list[_Key] = [key for keys, _ in tasks for key in keys]
    if not found.roots:
        registry += [(n, None, None, "codemate") for n in (0, 1, 3, 4)]
    statuses: dict[_Key, PhaseStatus] = {}
    for key in registry:
        if key[0] not in enabled:
            statuses[key] = _status(key, "skipped", "disabled")
        elif key[1] is None:
            statuses[key] = _status(key, "skipped", "no files to review")
        else:
            statuses[key] = _status(key, "pending")
    if found.orphans:
        key = (0, None, None, "codemate")
        reason = "no project manifest for: " + ", ".join(found.orphans)
        statuses[key] = _status(key, "skipped", reason if 0 in enabled else "disabled")
    if 2 not in enabled:
        statuses[_AGENT] = _status(_AGENT, "skipped", "disabled")
    elif 1 not in enabled:
        statuses[_AGENT] = _status(_AGENT, "skipped", "needs phase 1")
    else:
        statuses[_AGENT] = _status(_AGENT, "pending")  # settled by _settle, once phase 1 is over
    for phase, reason in _PLACEHOLDERS.items():
        key = (phase, None, None, "codemate")
        statuses[key] = _status(key, "skipped", reason)
    info.phases = list(statuses.values())
    run.write_info(info)


def _run_tasks(rec: _Recorder, tasks: list[_Task], jobs: int) -> dict[_Key, str]:
    """Run the enabled tasks in parallel; return a reason for each status whose task crashed."""
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {
            pool.submit(rec.guarded, keys, fn): keys
            for keys, fn in tasks
            if any(key[0] in rec.enabled for key in keys)
        }
    crashed: dict[_Key, str] = {}
    for future, keys in futures.items():
        error = future.exception()
        if error is not None:
            crashed.update(dict.fromkeys(keys, _describe(error)))
    return crashed


def _settle_agent_phase(phases: list[PhaseStatus]) -> None:
    """A pending phase 2 has work exactly when phase 1 ran for some root."""
    for p in phases:
        if _key(p) == _AGENT and p.status == "pending":
            if any(q.phase == 1 and q.status == "ran" for q in phases):
                p.status, p.reason = "ran", "surviving mutants are triaged by the agent"
            else:
                p.status, p.reason = "skipped", "phase 1 did not run"


_DID_NOT_FINISH = "phase did not finish"


def _settle(run: RunHandle, reasons: dict[_Key, str], default: str = _DID_NOT_FINISH) -> None:
    """Make every status final: one still pending or running never finished, so it failed."""
    info = run.read_info()
    _settle_agent_phase(info.phases)
    for p in info.phases:
        if p.status in ("pending", "running"):
            p.status = "failed"
            p.reason = reasons.get(_key(p), default)
    run.write_info(info)


def _mark_ended(run: RunHandle) -> None:
    info = run.read_info()
    info.state = "ended"
    run.write_info(info)


def _end(run: RunHandle, reasons: dict[_Key, str]) -> None:
    """End a run that never got far enough to render a report."""
    _settle(run, reasons)
    _mark_ended(run)


def _finish(run: RunHandle, reasons: dict[_Key, str], default: str = _DID_NOT_FINISH) -> None:
    """Settle the statuses, render the report, then mark the run ended, also when rendering fails.

    ``ended`` comes last: a reader that sees it (``status``, ``findings --wait``) finds the report.
    """
    try:
        _settle(run, reasons, default)
        render_reports(run)
    finally:
        _mark_ended(run)


def abandon_run(run: RunHandle, reason: str) -> None:
    """End a prepared run whose engine never ran it: each unfinished status fails with ``reason``."""
    _finish(run, {}, reason)


@dataclass
class PreparedRun:
    """A run whose scope is settled and whose statuses are registered, ready for its phases to run."""

    repo: Path
    opts: ReviewOptions
    config: Config
    changes: ChangeSet
    found: RootsResult
    run: RunHandle
    jobs: int


def _load_config(repo: Path, opts: ReviewOptions) -> Config:
    return load_config(repo, {"base": opts.base, "jobs": opts.jobs, "phases": opts.phases}, os.environ)


def _tasks(ctx: PhaseContext, found: RootsResult) -> list[_Task]:
    return [task for rf in found.roots for task in _root_tasks(ctx, rf)]


def _options_json(opts: ReviewOptions) -> dict:
    phases = sorted(opts.phases) if opts.phases is not None else None
    return {"base": opts.base, "all_files": opts.all_files, "phases": phases, "jobs": opts.jobs}


def prepare_review(repo: Path, opts: ReviewOptions) -> PreparedRun:
    """Scope the review, create its run and register every status; the phases do not run yet.

    The run stores what ``load_prepared`` needs to rebuild this in another process, and a first
    heartbeat, so the run reads as running before the engine has started. A failure here ends the run.
    """
    repo = Path(repo)
    config = _load_config(repo, opts)
    changes = collect_changes(repo, config.base, opts.all_files)
    found = find_roots(repo, changes.files, config.ignore)
    jobs = _resolve_jobs(opts, config)

    store = RunStore(repo)
    info = RunInfo(
        id=store.new_run_id(datetime.now(UTC)),
        state="running",
        mode=changes.mode,
        base_ref=changes.base_ref,
        base_sha=changes.base_sha,
        head_sha=changes.head_sha,
        dirty=changes.dirty,
        roots=[
            {"path": r.root.path, "language": r.root.language, "test_runner": r.root.test_runner}
            for r in found.roots
        ],
        phases=[],
    )
    run = store.create_run(info)
    try:
        run.write_json("changes.json", changes.to_dict())
        run.write_json("options.json", _options_json(opts))
        # The statuses are named by the tasks' keys; this context only builds them and never runs one.
        ctx = PhaseContext(repo, run, config, changes, SubprocessExecutor(), jobs)
        _register(run, info, _tasks(ctx, found), found, config.phases_enabled)
        run.write_heartbeat(time.time())
    except BaseException:
        _end(run, {})
        raise
    return PreparedRun(repo, opts, config, changes, found, run, jobs)


def execute_review(prepared: PreparedRun, executor: CommandExecutor | None = None) -> RunHandle:
    """Run the prepared run's phases under a heartbeat, render the report and end the run, whatever fails."""
    run = prepared.run
    crashed: dict[_Key, str] = {}
    try:
        with Heartbeat(run):
            ctx = PhaseContext(
                prepared.repo, run, prepared.config, prepared.changes,
                executor or SubprocessExecutor(), prepared.jobs,
            )  # fmt: skip
            enabled = prepared.config.phases_enabled
            crashed = _run_tasks(_Recorder(run, enabled), _tasks(ctx, prepared.found), prepared.jobs)
    finally:
        _finish(run, crashed)
    return run


def load_prepared(repo: Path, run_id: str) -> PreparedRun:
    """Rebuild a prepared run from its ``options.json`` and ``changes.json``; raises ``RunNotFound``."""
    repo = Path(repo)
    run = RunStore(repo).resolve(run_id)
    stored = run.read_json("options.json")
    phases = stored["phases"]
    opts = ReviewOptions(
        base=stored["base"],
        all_files=stored["all_files"],
        phases=set(phases) if phases is not None else None,
        jobs=stored["jobs"],
    )
    config = _load_config(repo, opts)
    changes = ChangeSet.from_dict(run.read_json("changes.json"))
    found = find_roots(repo, changes.files, config.ignore)
    return PreparedRun(repo, opts, config, changes, found, run, _resolve_jobs(opts, config))


def review(
    repo: Path, opts: ReviewOptions, executor: CommandExecutor | None = None
) -> RunHandle:
    """Review the work tree whose top level is ``repo``; the run always ends, whatever fails."""
    return execute_review(prepare_review(repo, opts), executor)
