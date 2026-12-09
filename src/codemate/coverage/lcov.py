"""LCOV parsing and per-line hit arithmetic."""
from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

LineHits = dict[int, int]
CoverageMap = dict[str, LineHits]


def repo_relative(sf: str, repo: Path, cwd: Path) -> str | None:
    path = Path(sf)
    if not path.is_absolute():
        path = Path(cwd) / path
    full = str(path.resolve())
    root = str(Path(repo).resolve())
    # normcase keeps the string length, so a prefix match can slice the original text.
    norm_full, norm_root = os.path.normcase(full), os.path.normcase(root)
    prefix = norm_root if norm_root.endswith(os.sep) else norm_root + os.sep
    if not norm_full.startswith(prefix):
        return None
    return full[len(prefix):].replace("\\", "/")


def _parse_da(payload: str) -> tuple[int, int] | None:
    parts = payload.split(",")
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def parse_lcov(text: str, repo: Path, cwd: Path) -> CoverageMap:
    """Parse LCOV text into repo-relative line hits; files outside ``repo`` are dropped."""
    result: CoverageMap = {}
    current: LineHits | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("SF:"):
            rel = repo_relative(line[3:].strip(), repo, cwd)
            current = None if rel is None else result.setdefault(rel, {})
        elif line == "end_of_record":
            current = None
        elif line.startswith("DA:") and current is not None:
            parsed = _parse_da(line[3:])
            if parsed is not None:
                number, hits = parsed
                current[number] = current.get(number, 0) + hits
    return result


def union(maps: Iterable[CoverageMap]) -> CoverageMap:
    """Merge coverage maps, summing hits per line."""
    merged: CoverageMap = {}
    for coverage in maps:
        for file, hits in coverage.items():
            target = merged.setdefault(file, {})
            for number, count in hits.items():
                target[number] = target.get(number, 0) + count
    return merged


def uncovered_blocks(hits: LineHits, changed: set[int]) -> list[tuple[int, int]]:
    """Maximal runs of changed, uncovered lines.

    A run starts and ends on changed, instrumented, uncovered lines. Any covered
    instrumented line breaks it, changed or not; lines absent from ``hits`` are
    not instrumented and do not.
    """
    blocks: list[tuple[int, int]] = []
    start: int | None = None
    last = 0
    for number in range(min(changed, default=1), max(changed, default=0) + 1):
        count = hits.get(number)
        if count is None:
            continue
        if count > 0:
            if start is not None:
                blocks.append((start, last))
                start = None
        elif number in changed:
            if start is None:
                start = number
            last = number
    if start is not None:
        blocks.append((start, last))
    return blocks
