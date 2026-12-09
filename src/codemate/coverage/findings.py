"""CM-COV findings from merged line coverage."""
from __future__ import annotations

from collections.abc import Sequence

from codemate.config import Thresholds
from codemate.coverage.lcov import CoverageMap, LineHits, uncovered_blocks
from codemate.model import Evidence, Finding, Location, Severity, finding_id
from codemate.phases.lizard_metrics import FunctionMetrics
from codemate.scope.git import ChangeSet, classify


def _finding(
    changes: ChangeSet,
    language: str,
    location: Location,
    anchor_key: str,
    title: str,
    message: str,
    details: dict,
) -> Finding:
    return Finding(
        finding_id("CM-COV", location.file, location.start_line, anchor_key),
        4,
        "CM-COV",
        Severity.MEDIUM,
        language,
        location,
        classify(location, changes),
        title,
        message,
        Evidence("coverage", None, details),
    )


def _changed_findings(
    file: str,
    hits: LineHits | None,
    changed: set[int],
    changes: ChangeSet,
    language: str,
) -> list[Finding]:
    if not changed:
        return []
    if hits is None:
        a, b = min(changed), max(changed)
        return [
            _finding(
                changes,
                language,
                Location(file, a, b),
                "unloaded",
                "No test loads this file",
                f"No test loads {file}; changed lines {a}-{b} are not covered",
                {"lines": [a, b], "loaded": False},
            )
        ]
    return [
        _finding(
            changes,
            language,
            Location(file, a, b),
            f"{a}-{b}",
            f"Uncovered changed lines {a}–{b}",
            f"Changed lines {a}-{b} of {file} are not executed by any test",
            {"lines": [a, b]},
        )
        for a, b in uncovered_blocks(hits, changed)
    ]


def _function_pct(hits: LineHits | None, m: FunctionMetrics) -> float | None:
    """Line coverage of a function, or None when it has no instrumented lines."""
    if hits is None:
        return 0.0
    instrumented = [n for n in hits if m.start_line <= n <= m.end_line]
    if not instrumented:
        return None
    covered = sum(1 for n in instrumented if hits[n] > 0)
    return 100.0 * covered / len(instrumented)


def _function_findings(
    file: str,
    hits: LineHits | None,
    functions: Sequence[FunctionMetrics],
    changes: ChangeSet,
    t: Thresholds,
    language: str,
) -> list[Finding]:
    out: list[Finding] = []
    for m in functions:
        pct = _function_pct(hits, m)
        if pct is None or pct >= t.function_coverage:
            continue
        shown = round(pct)
        out.append(
            _finding(
                changes,
                language,
                Location(file, m.start_line, m.end_line, m.name),
                m.name,
                f"`{m.name}` is {shown}% covered",
                f"{shown}% of the lines in `{m.name}` are covered, below {t.function_coverage}%",
                {"pct": pct, "function": m.name},
            )
        )
    return out


def coverage_findings(
    cov: CoverageMap,
    changes: ChangeSet,
    source_files: Sequence[str],
    functions: dict[str, list[FunctionMetrics]],
    t: Thresholds,
    language: str,
) -> list[Finding]:
    findings: list[Finding] = []
    if changes.mode == "changed":
        in_change = set(changes.files)
        for file in source_files:
            if file not in in_change:
                continue
            changed = changes.changed_lines.get(file, set())
            findings += _changed_findings(file, cov.get(file), changed, changes, language)
        return findings
    for file in source_files:
        findings += _function_findings(
            file, cov.get(file), functions.get(file, []), changes, t, language
        )
    return findings
