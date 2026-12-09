"""Plan one root's mutation batches: runs of lines to mutate, grouped by the test files that cover them.

A *run* is a maximal stretch of consecutive lines to mutate with no uncovered line (0 hits) and at
least one covered line (hits > 0). A line with no coverage entry at all (a ``}``, a blank, a comment, a
continuation line) stays inside its run: the mutation tool creates only the mutants whose whole location
lies inside one range, so a range that broke at such a line would drop every multi-line mutant.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping

from codemate.adapters.mutation import Batch, LineRange
from codemate.coverage.lcov import CoverageMap, LineHits
from codemate.coverage.runner import TestMap

# One group: the covering test files shared by its runs, and those runs.
_Group = tuple[tuple[str, ...], list[LineRange]]


def _stretches(wanted: set[int], hits: LineHits) -> Iterator[list[int]]:
    """Maximal stretches of consecutive ``wanted`` lines without an uncovered line."""
    stretch: list[int] = []
    for line in sorted(wanted):
        uncovered = hits.get(line) == 0
        if stretch and (uncovered or line != stretch[-1] + 1):
            yield stretch
            stretch = []
        if not uncovered:
            stretch.append(line)
    if stretch:
        yield stretch


def _group_runs(lines: Mapping[str, set[int]], test_map: TestMap, coverage: CoverageMap) -> list[_Group]:
    groups: dict[tuple[str, ...], list[LineRange]] = {}
    for file, wanted in lines.items():
        hits, covering = coverage.get(file, {}), test_map.get(file, {})
        for stretch in _stretches(wanted, hits):
            # The union of its covered lines' test files; none means no covered line: not a run.
            tests = sorted({t for n in stretch if hits.get(n, 0) > 0 for t in covering.get(n, ())})
            if tests:
                groups.setdefault(tuple(tests), []).append(LineRange(file, stretch[0], stretch[-1]))
    return sorted(groups.items(), key=lambda item: item[0])


def _size(group: _Group) -> int:
    return sum(r.end - r.start + 1 for r in group[1])


def _chunk(groups: list[_Group], max_batches: int) -> list[list[_Group]]:
    limit = max(1, max_batches)
    if len(groups) <= limit:
        return [[group] for group in groups]
    target = math.ceil(sum(_size(group) for group in groups) / limit)
    chunks: list[list[_Group]] = []
    current: list[_Group] = []
    size = 0
    for group in groups:
        current.append(group)
        size += _size(group)
        if size >= target and len(chunks) < limit - 1:
            chunks.append(current)
            current, size = [], 0
    if current:
        chunks.append(current)
    return chunks


def plan_batches(
    lines: Mapping[str, set[int]], test_map: TestMap, coverage: CoverageMap, max_batches: int
) -> list[Batch]:
    """At most ``max_batches`` batches over the runs of ``lines``; each runs only its covering test files.

    Runs never touch (an uncovered or unwanted line separates two runs of a file), so a batch's
    ranges are its runs, sorted.
    """
    chunks = _chunk(_group_runs(lines, test_map, coverage), max_batches)
    planned = [
        (
            tuple(sorted((r for _, runs in chunk for r in runs), key=lambda r: (r.file, r.start))),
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
