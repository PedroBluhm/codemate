"""Phase 0 and phase 3 metrics from lizard: complexity, function length, parameter count."""
from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

import lizard

from codemate.config import Thresholds
from codemate.model import (
    Evidence,
    Finding,
    Location,
    PhaseStatus,
    Severity,
    finding_id,
)
from codemate.phases.base import PhaseContext, PhaseOutcome
from codemate.scope.git import ChangeSet, classify
from codemate.scope.roots import RootFiles


@dataclass(frozen=True)
class FunctionMetrics:
    name: str
    start_line: int
    end_line: int
    ccn: int
    nloc: int
    params: int


def analyze_functions(repo: Path, files: Sequence[str]) -> dict[str, list[FunctionMetrics]]:
    """Per-file function metrics. A file lizard fails on is left out of the result."""
    result: dict[str, list[FunctionMetrics]] = {}
    for file in files:
        try:
            info = lizard.analyze_file(str(repo / file))
        except Exception:  # noqa: BLE001, S112 - lizard raises assorted errors; caller names the file
            continue
        result[file] = [
            FunctionMetrics(
                f.name,
                f.start_line,
                f.end_line,
                f.cyclomatic_complexity,
                f.nloc,
                f.parameter_count,
            )
            for f in info.function_list
        ]
    return result


def _touches_change(m: FunctionMetrics, changed: set[int]) -> bool:
    return any(m.start_line <= n <= m.end_line for n in changed)


def _finding(
    rule: str,
    phase: int,
    severity: Severity,
    language: str,
    file: str,
    m: FunctionMetrics,
    changes: ChangeSet,
    title: str,
    message: str,
) -> Finding:
    location = Location(file, m.start_line, m.end_line, m.name)
    details = {"ccn": m.ccn, "nloc": m.nloc, "params": m.params}
    return Finding(
        finding_id(rule, file, m.start_line, m.name),
        phase,
        rule,
        severity,
        language,
        location,
        classify(location, changes),
        title,
        message,
        Evidence("lizard", None, details),
    )


def lizard_findings(
    metrics: dict[str, list[FunctionMetrics]],
    changes: ChangeSet,
    t: Thresholds,
    language: str,
) -> tuple[list[Finding], list[Finding]]:
    """Return (phase-0 findings, phase-3 findings)."""
    phase0: list[Finding] = []
    phase3: list[Finding] = []
    for file, functions in metrics.items():
        changed = changes.changed_lines.get(file, set())
        for m in functions:
            if changes.mode == "changed" and not _touches_change(m, changed):
                continue
            args = (language, file, m, changes)
            if m.ccn > t.ccn_medium:
                high = m.ccn > t.ccn_high
                phase0.append(
                    _finding(
                        "CM-CPLX",
                        0,
                        Severity.HIGH if high else Severity.MEDIUM,
                        *args,
                        f"Cyclomatic complexity {m.ccn} in `{m.name}`",
                        f"CCN {m.ccn} > {t.ccn_high if high else t.ccn_medium}",
                    )
                )
            if m.nloc > t.nloc:
                phase3.append(
                    _finding(
                        "CM-LONG",
                        3,
                        Severity.LOW,
                        *args,
                        f"Long function `{m.name}` ({m.nloc} NLOC)",
                        f"{m.nloc} NLOC > {t.nloc}",
                    )
                )
            if m.params > t.params:
                phase3.append(
                    _finding(
                        "CM-PARAMS",
                        3,
                        Severity.LOW,
                        *args,
                        f"Too many parameters in `{m.name}` ({m.params})",
                        f"{m.params} parameters > {t.params}",
                    )
                )
    return phase0, phase3


def run_lizard(ctx: PhaseContext, rf: RootFiles) -> list[PhaseOutcome]:
    started = time.monotonic()
    metrics = analyze_functions(ctx.repo, rf.files)
    failed = [f for f in rf.files if f not in metrics]
    phase0, phase3 = lizard_findings(
        metrics, ctx.changes, ctx.config.thresholds, rf.root.language
    )
    duration = time.monotonic() - started
    reason = f"lizard failed on: {', '.join(failed)}" if failed else None
    tool_version = version("lizard")

    def status(phase: int) -> PhaseStatus:
        return PhaseStatus(
            phase, rf.root.path, "lizard", "ran", reason, tool_version, duration,
            language=rf.root.language,
        )  # fmt: skip

    return [PhaseOutcome(status(0), phase0), PhaseOutcome(status(3), phase3)]
