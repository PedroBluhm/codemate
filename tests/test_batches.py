import pytest

from codemate.mutation.batches import parallelism, plan_batches

A, B = "t/a.test.ts", "t/b.test.ts"
# Hits per line: a line missing from a file's map has no coverage entry (a `}`, a blank, a comment).
COV = {
    "src/a.ts": {1: 1, 2: 1, 4: 0, 5: 2, 8: 0},  # 3, 6, 7 and 9 un-instrumented; 4 and 8 uncovered
    "src/b.ts": {10: 1, 11: 1},
    "src/c.ts": {1: 1, 2: 1},  # two covered lines, each covered by a different test file
}
TM = {
    "src/a.ts": {1: [A], 2: [A], 5: [A, B]},
    "src/b.ts": {10: [B], 11: [B]},
    "src/c.ts": {1: [A], 2: [B]},
}
EVERY_LINE_OF_A = set(range(1, 10))


def plan(lines, max_batches=8):
    return plan_batches(lines, TM, COV, max_batches)


def shape(batches):
    return [(b.number, b.test_files, [(r.file, r.start, r.end) for r in b.ranges]) for b in batches]


def test_a_closing_line_without_coverage_joins_its_run():
    assert shape(plan({"src/a.ts": {1, 2, 3}})) == [(1, (A,), [("src/a.ts", 1, 3)])]


def test_an_uncovered_line_splits_a_run_and_stays_out_of_every_range():
    assert shape(plan({"src/a.ts": EVERY_LINE_OF_A})) == [
        (1, (A,), [("src/a.ts", 1, 3)]),
        (2, (A, B), [("src/a.ts", 5, 7)]),
    ]


def test_contiguous_lines_covered_by_different_tests_stay_in_one_range():
    assert shape(plan({"src/c.ts": {1, 2, 3}})) == [(1, (A, B), [("src/c.ts", 1, 3)])]


def test_a_run_without_a_covered_line_is_dropped():
    # 3 alone, 6-7 and 9: un-instrumented lines only. 8 is uncovered.
    assert plan({"src/a.ts": {3, 6, 7, 8, 9}}) == []


def test_runs_group_by_their_covering_test_files():
    assert shape(plan({"src/a.ts": EVERY_LINE_OF_A, "src/b.ts": {10, 11}})) == [
        (1, (A,), [("src/a.ts", 1, 3)]),
        (2, (A, B), [("src/a.ts", 5, 7)]),
        (3, (B,), [("src/b.ts", 10, 11)]),
    ]


def test_groups_merge_into_chunks_balanced_by_line_count():
    # Groups (A,) 3 lines, (A, B) 3 lines, (B,) 2 lines: the first chunk closes at 6 >= ceil(8 / 2).
    assert shape(plan({"src/a.ts": EVERY_LINE_OF_A, "src/b.ts": {10, 11}}, 2)) == [
        (1, (A, B), [("src/a.ts", 1, 3), ("src/a.ts", 5, 7)]),
        (2, (B,), [("src/b.ts", 10, 11)]),
    ]


def test_nothing_covered_means_no_batches():
    assert plan({"src/a.ts": {4}, "src/gone.ts": {1}}, 4) == []


@pytest.mark.parametrize("jobs, parallel, expected", [
    (1, True, (1, 1)), (2, True, (2, 1)), (4, True, (2, 2)), (8, True, (4, 2)), (8, False, (1, 1)),
])
def test_parallelism(jobs, parallel, expected):
    assert parallelism(jobs, parallel) == expected
