import pytest

from codemate.mutation.batches import parallelism, plan_batches

A, B = "t/a.test.ts", "t/b.test.ts"
TM = {"src/a.ts": {1: [A], 2: [A], 3: [A], 5: [A, B]}, "src/b.ts": {10: [B], 11: [B]}}


def shape(batches):
    return [(b.number, b.test_files, [(r.file, r.start, r.end) for r in b.ranges]) for b in batches]


def test_uncovered_lines_are_dropped():
    assert shape(plan_batches({"src/a.ts": {1, 4}}, TM, 8)) == [(1, (A,), [("src/a.ts", 1, 1)])]


def test_lines_group_by_their_covering_test_files():
    assert shape(plan_batches({"src/a.ts": {1, 2, 3, 5}, "src/b.ts": {10, 11}}, TM, 8)) == [
        (1, (A,), [("src/a.ts", 1, 3)]),
        (2, (A, B), [("src/a.ts", 5, 5)]),
        (3, (B,), [("src/b.ts", 10, 11)]),
    ]


def test_groups_merge_into_balanced_chunks():
    assert shape(plan_batches({"src/a.ts": {1, 2, 3, 5}, "src/b.ts": {10, 11}}, TM, 2)) == [
        (1, (A,), [("src/a.ts", 1, 3)]),
        (2, (A, B), [("src/a.ts", 5, 5), ("src/b.ts", 10, 11)]),
    ]


def test_nothing_covered_means_no_batches():
    assert plan_batches({"src/a.ts": {4}, "src/c.ts": {1}}, TM, 4) == []


@pytest.mark.parametrize("jobs, parallel, expected", [
    (1, True, (1, 1)), (2, True, (2, 1)), (4, True, (2, 2)), (8, True, (4, 2)), (8, False, (1, 1)),
])
def test_parallelism(jobs, parallel, expected):
    assert parallelism(jobs, parallel) == expected
