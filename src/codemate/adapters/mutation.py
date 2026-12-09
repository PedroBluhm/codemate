"""Types shared by the mutation phase and the language adapters."""

from __future__ import annotations

from dataclasses import dataclass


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
