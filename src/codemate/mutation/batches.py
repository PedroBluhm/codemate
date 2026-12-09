"""Group the lines to mutate into batches by the test files that cover them."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

from codemate.adapters.mutation import Batch, LineRange
from codemate.coverage.runner import TestMap

# One group: the covering test files shared by its lines, and those (file, line) pairs.
_Group = tuple[tuple[str, ...], list[tuple[str, int]]]


def _group_by_tests(lines: Mapping[str, set[int]], test_map: TestMap) -> list[_Group]:
    groups: dict[tuple[str, ...], list[tuple[str, int]]] = {}
    for file, wanted in lines.items():
        covered = test_map.get(file)
        if not covered:
            continue
        for line in wanted:
            tests = covered.get(line)
            if tests:
                groups.setdefault(tuple(tests), []).append((file, line))
    return sorted(groups.items(), key=lambda item: item[0])


def _chunk(groups: list[_Group], max_batches: int) -> list[list[_Group]]:
    limit = max(1, max_batches)
    if len(groups) <= limit:
        return [[group] for group in groups]
    total = sum(len(group[1]) for group in groups)
    target = math.ceil(total / limit)
    chunks: list[list[_Group]] = []
    current: list[_Group] = []
    size = 0
    for group in groups:
        current.append(group)
        size += len(group[1])
        if size >= target and len(chunks) < limit - 1:
            chunks.append(current)
            current, size = [], 0
    if current:
        chunks.append(current)
    return chunks


def _ranges(points: Iterable[tuple[str, int]]) -> tuple[LineRange, ...]:
    ranges: list[LineRange] = []
    for file, line in sorted(points):
        last = ranges[-1] if ranges else None
        if last and last.file == file and line == last.end + 1:
            ranges[-1] = LineRange(file, last.start, line)
        else:
            ranges.append(LineRange(file, line, line))
    return tuple(ranges)


def plan_batches(lines: Mapping[str, set[int]], test_map: TestMap, max_batches: int) -> list[Batch]:
    chunks = _chunk(_group_by_tests(lines, test_map), max_batches)
    planned = [
        (
            _ranges(point for _, points in chunk for point in points),
            tuple(sorted({test for tests, _ in chunk for test in tests})),
        )
        for chunk in chunks
    ]
    planned.sort(key=lambda item: (item[0][0].file, item[0][0].start))
    return [Batch(number, ranges, tests) for number, (ranges, tests) in enumerate(planned, 1)]


def parallelism(jobs: int, parallel: bool) -> tuple[int, int]:
    """Return (slots, concurrency): worker slots and test processes per slot."""
    if not parallel:
        return 1, 1
    concurrency = 2 if jobs >= 4 else 1
    return max(1, jobs // concurrency), concurrency
