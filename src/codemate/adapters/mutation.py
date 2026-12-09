"""Types shared by the mutation phase and the language adapters."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True)
class LineRange:
    file: str  # repo-relative POSIX
    start: int
    end: int  # inclusive


@dataclass(frozen=True)
class Batch:
    number: int  # 1-based, in order of first range
    ranges: tuple[LineRange, ...]  # sorted by (file, start)
    test_files: tuple[str, ...]  # repo-relative, sorted: union of the covering files of its lines


class MutantStatus(StrEnum):
    KILLED = "killed"
    SURVIVED = "survived"
    NO_COVERAGE = "no_coverage"
    TIMEOUT = "timeout"
    ERROR = "error"
    IGNORED = "ignored"


@dataclass(frozen=True)
class Mutant:
    id: str
    file: str  # repo-relative POSIX
    start_line: int
    start_col: int  # 1-based
    end_line: int
    end_col: int  # 1-based, exclusive
    mutator: str  # e.g. "LogicalOperator", "StringLiteral"
    original: str  # source text the mutant replaces
    replacement: str
    status: MutantStatus
    covered_by: tuple[str, ...]  # test names
    killed_by: tuple[str, ...]
    static: bool = False

    def to_evidence(self) -> dict:
        return {
            "id": self.id,
            "mutator": self.mutator,
            "line": self.start_line,
            "column": self.start_col,
            "end_line": self.end_line,
            "original": self.original,
            "replacement": self.replacement,
            "status": str(self.status),
            "covered_by": list(self.covered_by),
            "static": self.static,
        }
