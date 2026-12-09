"""Types shared by the mutation phase and the language adapters."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from codemate.exec import CommandExecutor
    from codemate.phases.base import PhaseContext
    from codemate.scope.roots import ProjectRoot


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
    string_literal: bool = False  # it replaces a string literal: the class-string filter applies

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


class MutatorUnavailable(Exception):
    """str(error) is the skip reason shown in the report."""


@dataclass(frozen=True)
class MutatorTool:
    command: tuple[str, ...]  # argv prefix, e.g. ("node", "<abs>/@stryker-mutator/core/bin/stryker.js")
    version: str
    source: Literal["target", "codemate"]


@dataclass
class BatchResult:
    mutants: list[Mutant]
    raw_ref: str | None  # run-relative POSIX path of the raw report
    error: str | None = None  # one line, when the batch failed


class Mutator(Protocol):
    tool: str

    def skip_reason(self, root: ProjectRoot) -> str | None: ...

    def setup(self, repo: Path, root: ProjectRoot, executor: CommandExecutor) -> MutatorTool:
        """The tool to run; raises ``MutatorUnavailable`` when it cannot be found or installed."""
        ...

    def run_batch(
        self, ctx: PhaseContext, root: ProjectRoot, tool: MutatorTool, batch: Batch,
        concurrency: int, worker: int,
    ) -> BatchResult: ...


class UnsupportedMutator:
    """A language without mutation testing yet: every root is skipped with ``reason``."""

    def __init__(self, tool: str, reason: str) -> None:
        self.tool = tool
        self.reason = reason

    def skip_reason(self, root: ProjectRoot) -> str | None:
        return self.reason

    def setup(self, repo: Path, root: ProjectRoot, executor: CommandExecutor) -> MutatorTool:
        raise MutatorUnavailable(self.reason)

    def run_batch(
        self, ctx: PhaseContext, root: ProjectRoot, tool: MutatorTool, batch: Batch,
        concurrency: int, worker: int,
    ) -> BatchResult:
        raise MutatorUnavailable(self.reason)
