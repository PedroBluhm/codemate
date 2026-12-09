"""Turn one batch's mutants into findings, dismissed records and a status tally."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from codemate.adapters.mutation import Mutant, MutantStatus
from codemate.model import (
    Dismissed,
    Evidence,
    Finding,
    Location,
    Scope,
    Severity,
    finding_id,
)
from codemate.scope.git import ChangeSet, classify

_MAX_TEXT = 60


@dataclass
class MutationTally:
    killed: int = 0
    survived: int = 0
    timeout: int = 0
    no_coverage: int = 0
    errors: int = 0
    dismissed: int = 0

    def add(self, other: MutationTally) -> None:
        self.killed += other.killed
        self.survived += other.survived
        self.timeout += other.timeout
        self.no_coverage += other.no_coverage
        self.errors += other.errors
        self.dismissed += other.dismissed

    def summary(self) -> str:
        text = (
            f"{self.killed} killed, {self.survived} survived, {self.timeout} timed out, "
            f"{self.no_coverage} no coverage, {self.errors} errors"
        )
        if self.dismissed > 0:
            text += f"; {self.dismissed} dismissed as class strings"
        return text


@dataclass
class MutationFindings:
    findings: list[Finding] = field(default_factory=list)
    dismissed: list[Dismissed] = field(default_factory=list)
    tally: MutationTally = field(default_factory=MutationTally)


def _short(text: str) -> str:
    flat = " ".join(text.split())
    return flat[:_MAX_TEXT] + "…" if len(flat) > _MAX_TEXT else flat


def _in_gap(m: Mutant, gaps: Sequence[Location]) -> bool:
    return any(g.file == m.file and m.start_line <= g.end_line and g.start_line <= m.end_line for g in gaps)


def _ordered(group: list[Mutant]) -> list[Mutant]:
    return sorted(group, key=lambda m: (m.start_col, m.id))


def _survived_finding(
    group: list[Mutant], changes: ChangeSet, language: str, raw_ref: str | None, tool: str
) -> Finding:
    mutants = _ordered(group)
    first = mutants[0]
    file, line, k = first.file, first.start_line, len(mutants)
    o, r = _short(first.original), _short(first.replacement)
    if k == 1:
        title = f"Surviving mutant: `{o}` → `{r}`"
        message = f"No test failed when `{o}` became `{r}` on line {line}"
    else:
        title = f"{k} surviving mutants: `{o}` → `{r}` and {k - 1} more"
        message = f"No test failed for any of the {k} mutants on line {line}"
    location = Location(file, line, line)
    scope = classify(location, changes)
    return Finding(
        id=finding_id("CM-MUT", file, line, ""),
        phase=1,
        rule="CM-MUT",
        severity=Severity.HIGH if scope == Scope.CHANGED_LINES else Severity.MEDIUM,
        language=language,
        location=location,
        scope=scope,
        title=title,
        message=message,
        evidence=Evidence(tool, raw_ref, {"mutants": [m.to_evidence() for m in mutants]}),
    )


def _partial_coverage_finding(
    group: list[Mutant], changes: ChangeSet, language: str, raw_ref: str | None, tool: str
) -> Finding:
    mutants = _ordered(group)
    file, line, k = mutants[0].file, mutants[0].start_line, len(mutants)
    end = max(m.end_line for m in mutants)
    location = Location(file, line, end)
    return Finding(
        id=finding_id("CM-COV", file, line, "mutants"),
        phase=4,
        rule="CM-COV",
        severity=Severity.MEDIUM,
        language=language,
        location=location,
        scope=classify(location, changes),
        title=f"Line {line}: a mutant no test reaches" if k == 1 else f"Line {line}: {k} mutants no test reaches",
        message=f"Tests run line {line} but never reach the code these mutants change",
        evidence=Evidence(
            tool, raw_ref, {"lines": [line, end], "mutants": [m.to_evidence() for m in mutants], "partial": True}
        ),
    )


def mutation_findings(
    mutants: Sequence[Mutant],
    changes: ChangeSet,
    language: str,
    raw_ref: str | None,
    coverage_gaps: Sequence[Location],
    class_pattern: str,
    tool: str,
) -> MutationFindings:
    out = MutationFindings()
    tally = out.tally
    survivors: dict[tuple[str, int], list[Mutant]] = defaultdict(list)
    uncovered: dict[tuple[str, int], list[Mutant]] = defaultdict(list)

    for m in mutants:
        if class_pattern and m.mutator == "StringLiteral" and re.match(class_pattern, m.original):
            tally.dismissed += 1
            if m.status in (MutantStatus.SURVIVED, MutantStatus.NO_COVERAGE):
                out.dismissed.append(
                    Dismissed(
                        "CM-MUT", m.file, m.start_line, "class-string mutant",
                        f"`{_short(m.original)}` → `{_short(m.replacement)}`", tool,
                    )
                )
            continue
        if m.status == MutantStatus.KILLED:
            tally.killed += 1
        elif m.status == MutantStatus.TIMEOUT:
            tally.timeout += 1
        elif m.status == MutantStatus.ERROR:
            tally.errors += 1
        elif m.status == MutantStatus.SURVIVED:
            tally.survived += 1
            survivors[(m.file, m.start_line)].append(m)
        elif m.status == MutantStatus.NO_COVERAGE:
            tally.no_coverage += 1
            if not _in_gap(m, coverage_gaps):
                uncovered[(m.file, m.start_line)].append(m)

    found = [_survived_finding(g, changes, language, raw_ref, tool) for g in survivors.values()]
    found += [_partial_coverage_finding(g, changes, language, raw_ref, tool) for g in uncovered.values()]
    out.findings = sorted(found, key=lambda f: (f.location.file, f.location.start_line, f.rule))
    return out
