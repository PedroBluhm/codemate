"""``codemate review``: scope, run every phase per project root, write the run and its report."""
from __future__ import annotations

import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from codemate.adapters import ADAPTERS
from codemate.config import Config, load_config
from codemate.coverage.findings import coverage_findings
from codemate.coverage.runner import run_coverage
from codemate.exec import CommandExecutor, SubprocessExecutor
from codemate.model import PhaseStatus, RunInfo
from codemate.phases.base import PhaseContext, PhaseOutcome
from codemate.phases.duplication import run_jscpd
from codemate.phases.lint import run_lint
from codemate.phases.lizard_metrics import (
    FunctionMetrics,
    analyze_functions,
    run_lizard,
)
from codemate.render.report import render_reports
from codemate.scope.git import collect_changes
from codemate.scope.roots import RootFiles, find_roots
from codemate.store import RunHandle, RunStore

_PLACEHOLDERS = {
    1: "mutation testing arrives in M2",
    2: "needs phase 1",
    5: "N+1 arrives in M6",
}
_Key = tuple[int, str | None, str]


@dataclass
class ReviewOptions:
    base: str | None = None
    all_files: bool = False
    phases: set[int] | None = None
    jobs: int | None = None


def _status(key: _Key, status: str, reason: str | None = None) -> PhaseStatus:
    phase, root, tool = key
    return PhaseStatus(phase, root, tool, status, reason)  # type: ignore[arg-type]


def _root_keys(rf: RootFiles) -> list[_Key]:
    path = rf.root.path
    lint_tool = ADAPTERS[rf.root.language].linter.tool
    return [
        (0, path, "lizard"), (3, path, "lizard"), (3, path, "jscpd"),
        (4, path, "coverage"), (4, path, lint_tool),
    ]  # fmt: skip


class _Recorder:
    """Thread-safe sink that turns phase results into statuses and findings in the run."""

    def __init__(self, run: RunHandle, enabled: set[int]) -> None:
        self.run = run
        self.enabled = enabled

    def record(self, outcomes: list[PhaseOutcome]) -> None:
        for outcome in outcomes:
            if outcome.status.phase not in self.enabled:
                continue
            self.run.append_findings(outcome.findings)
            self.run.update_phase(outcome.status)

    def guarded(self, keys: list[_Key], fn: Callable[[], list[PhaseOutcome]]) -> None:
        live = [k for k in keys if k[0] in self.enabled]
        for key in live:
            self.run.update_phase(_status(key, "running"))
        try:
            outcomes = fn()
        except Exception as e:  # noqa: BLE001 - a phase must never stop the others
            reason = f"{type(e).__name__}: {e}"
            for key in live:
                self.run.update_phase(_status(key, "failed", reason))
            return
        self.record(outcomes)


def _coverage_task(ctx: PhaseContext, rf: RootFiles) -> list[PhaseOutcome]:
    root = rf.root
    adapter = ADAPTERS[root.language]
    result = run_coverage(ctx, root)
    findings = []
    if result.status.status == "ran":
        source = [f for f in rf.files if not adapter.is_test_file(f)]
        functions: dict[str, list[FunctionMetrics]] = {}
        if ctx.changes.mode == "all":
            functions = analyze_functions(ctx.repo, source)
        findings = coverage_findings(
            result.coverage, ctx.changes, source, functions,
            ctx.config.thresholds, root.language,
        )  # fmt: skip
    return [PhaseOutcome(result.status, findings)]


def _resolve_jobs(opts: ReviewOptions, config: Config) -> int:
    return opts.jobs or config.jobs or os.cpu_count() or 1


def review(
    repo: Path, opts: ReviewOptions, executor: CommandExecutor | None = None
) -> RunHandle:
    repo = Path(repo)
    cli = {"base": opts.base, "jobs": opts.jobs, "phases": opts.phases}
    config = load_config(repo, cli, os.environ)
    changes = collect_changes(repo, config.base, opts.all_files)
    found = find_roots(repo, changes.files, config.ignore)
    enabled = config.phases_enabled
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
    run.write_json("changes.json", changes.to_dict())

    # Register every status up front: disabled ones are final, the rest start pending.
    registry: list[_Key] = []
    for rf in found.roots:
        registry += _root_keys(rf)
    if not found.roots:
        registry += [(n, None, "codemate") for n in (0, 3, 4)]
    statuses: dict[_Key, PhaseStatus] = {}
    for key in registry:
        if key[0] not in enabled:
            statuses[key] = _status(key, "skipped", "disabled")
        elif key[1] is None:
            statuses[key] = _status(key, "skipped", "no files to review")
        else:
            statuses[key] = _status(key, "pending")
    if found.orphans:
        key = (0, None, "codemate")
        reason = "no project manifest for: " + ", ".join(found.orphans)
        statuses[key] = _status(key, "skipped", reason if 0 in enabled else "disabled")
    for phase, reason in _PLACEHOLDERS.items():
        key = (phase, None, "codemate")
        statuses[key] = _status(key, "skipped", reason)
    info.phases = list(statuses.values())
    run.write_info(info)

    rec = _Recorder(run, enabled)
    ctx = PhaseContext(repo, run, config, changes, executor or SubprocessExecutor(), jobs)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for rf in found.roots:
            path = rf.root.path
            lint_tool = ADAPTERS[rf.root.language].linter.tool
            if 4 in enabled:
                pool.submit(
                    rec.guarded, [(4, path, "coverage")],
                    lambda rf=rf: _coverage_task(ctx, rf),
                )  # fmt: skip
                pool.submit(
                    rec.guarded, [(4, path, lint_tool)], lambda rf=rf: [run_lint(ctx, rf)]
                )
            if 3 in enabled:
                pool.submit(
                    rec.guarded, [(3, path, "jscpd")], lambda rf=rf: [run_jscpd(ctx, rf)]
                )
            if 0 in enabled or 3 in enabled:
                pool.submit(
                    rec.guarded, [(0, path, "lizard"), (3, path, "lizard")],
                    lambda rf=rf: run_lizard(ctx, rf),
                )  # fmt: skip

    info = run.read_info()
    info.state = "ended"
    run.write_info(info)
    render_reports(run)
    return run
