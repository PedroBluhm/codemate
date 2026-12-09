from __future__ import annotations

import threading
import time

import pytest

from codemate.adapters import ADAPTERS
from codemate.adapters.mutation import (
    BatchResult,
    Mutant,
    MutantStatus,
    MutatorTool,
    MutatorUnavailable,
)
from codemate.config import load_config
from codemate.coverage.runner import CoverageResult
from codemate.model import PhaseStatus
from codemate.mutation.pipeline import run_mutation
from codemate.phases.base import PhaseContext
from codemate.scope.git import ChangeSet
from codemate.scope.roots import ProjectRoot, RootFiles
from tests.helpers import FakeExecutor, new_run_in

ROOT = ProjectRoot("", "typescript", "vitest")
A, B, C = "test/a.test.ts", "test/b.test.ts", "test/c.test.ts"
# Lines 1, 3 and 5 of src/a.ts are covered, each by its own test file; 2 and 4 are uncovered and split
# them: three runs, three batches.
TEST_MAP = {"src/a.ts": {1: [A], 3: [B], 5: [C]}}
COVERAGE = {"src/a.ts": {1: 1, 2: 0, 3: 1, 4: 0, 5: 1}}
TOOL = MutatorTool(("node", "stryker.js"), "10.1.1", "codemate")
WAIT_S = 10


class FakeMutator:
    """A ``Mutator`` with a canned ``BatchResult`` (or exception) per batch number.

    Each ``run_batch`` call is recorded as ``(batch number, concurrency, worker, workers active then)``.
    ``barrier`` holds every batch until that many are running; ``waits[n]`` holds batch ``n`` until set.
    """

    def __init__(self, tool: str = "stryker") -> None:
        self.tool = tool
        self.results: dict[int, BatchResult | Exception] = {}
        self.skip: str | None = None
        self.setup_error: Exception | None = None
        self.sleep = 0.0
        self.barrier: threading.Barrier | None = None
        self.waits: dict[int, threading.Event] = {}
        self.setup_calls = 0
        self.calls: list[tuple[int, int, int, frozenset[int]]] = []
        self.batches = []
        self.finished: list[int] = []
        self._active: set[int] = set()
        self._lock = threading.Lock()

    def skip_reason(self, root):
        return self.skip

    def setup(self, repo, root, executor):
        self.setup_calls += 1
        if self.setup_error is not None:
            raise self.setup_error
        return TOOL

    def run_batch(self, ctx, root, tool, batch, concurrency, worker):
        with self._lock:
            self._active.add(worker)
            self.calls.append((batch.number, concurrency, worker, frozenset(self._active)))
            self.batches.append(batch)
        try:
            if self.barrier is not None:
                self.barrier.wait()
            if batch.number in self.waits:
                assert self.waits[batch.number].wait(WAIT_S)
            if self.sleep:
                time.sleep(self.sleep)
            result = self.results.get(batch.number, BatchResult([], None))
            if isinstance(result, Exception):
                raise result
            return result
        finally:
            with self._lock:
                self._active.discard(worker)
                self.finished.append(batch.number)


def mutant(line: int, status: MutantStatus = MutantStatus.SURVIVED, file: str = "src/a.ts") -> Mutant:
    return Mutant(f"m{line}", file, line, 3, line, 8, "EqualityOperator", "a > b", "a >= b", status, (), ())


def survivor_batch(line: int) -> BatchResult:
    return BatchResult([mutant(line)], f"raw/mutation/root-typescript/batch-{line}.json")


@pytest.fixture
def fake(monkeypatch) -> FakeMutator:
    f = FakeMutator()
    monkeypatch.setattr(ADAPTERS["typescript"], "mutator", f)
    return f


def _ctx(tmp_path, jobs=8, changed=None, mode="changed", parallel=True) -> PhaseContext:
    lines = {"src/a.ts": {1, 2, 3, 4, 5}} if changed is None else changed
    changes = ChangeSet(mode, "main", "b", "h", False, sorted(lines), lines)
    config = load_config(tmp_path, {}, {})
    config.mutation.parallel = parallel
    return PhaseContext(tmp_path, new_run_in(tmp_path), config, changes, FakeExecutor(), jobs)


def _coverage(status="ran", reason=None, test_map=None, test_files=(A, B, C)) -> CoverageResult:
    """The coverage run's result; a given ``test_map`` gets a hit count of 1 on each of its lines."""
    ps = PhaseStatus(4, "", "coverage", status, reason, language="typescript")
    if test_map is None:
        return CoverageResult(ps, COVERAGE, TEST_MAP, list(test_files))
    hits = {f: {n: 1 for n in lines} for f, lines in test_map.items()}
    return CoverageResult(ps, hits, test_map, list(test_files))


def _run(ctx, files=("src/a.ts",), coverage=None, gaps=()):
    return list(run_mutation(ctx, RootFiles(ROOT, list(files)), coverage or _coverage(), list(gaps)))


def _state(outcome) -> tuple[str, str | None]:
    return outcome.status.status, outcome.status.reason


def test_skip_reason_wins(tmp_path, fake):
    fake.skip = "node:test mutation testing arrives in M3"
    [out] = _run(_ctx(tmp_path), coverage=_coverage("failed", "tests failed"))
    assert _state(out) == ("skipped", "node:test mutation testing arrives in M3")
    assert (out.status.phase, out.status.root, out.status.language, out.status.tool) == (1, "", "typescript", "stryker")
    assert fake.setup_calls == 0


@pytest.mark.parametrize(("status", "reason", "expected"), [
    ("failed", "tests failed", "needs coverage (failed: tests failed)"),
    ("skipped", None, "needs coverage (skipped)"),
])
def test_needs_coverage(tmp_path, fake, status, reason, expected):
    [out] = _run(_ctx(tmp_path), coverage=_coverage(status, reason))
    assert _state(out) == ("skipped", expected)
    assert fake.setup_calls == 0


@pytest.mark.parametrize(("mode", "expected"), [
    ("changed", "no covered changed lines to mutate"),
    ("all", "no covered lines to mutate"),
])
def test_no_covered_changed_lines_skips_before_setup(tmp_path, fake, mode, expected):
    ctx = _ctx(tmp_path, changed={"src/a.ts": {9}, "src/gone.ts": {4}}, mode=mode)
    [out] = _run(ctx, files=("src/a.ts", "src/gone.ts"), coverage=_coverage(test_map={"src/b.ts": {1: [A]}}))
    assert _state(out) == ("skipped", expected)
    assert fake.setup_calls == 0 and fake.calls == []
    assert ctx.executor.calls == []


def test_all_mode_mutates_the_runs_of_every_line_of_the_root_files(tmp_path, fake):
    (tmp_path / "src").mkdir()
    # Line 6 (the closing brace) has no coverage entry: it joins line 5's run.
    (tmp_path / "src" / "a.ts").write_bytes(b"a;\nb;\nc;\r\nd;\ne(() => {\n});\n")
    _run(_ctx(tmp_path, changed={}, mode="all"))
    assert sorted((r.file, r.start, r.end) for b in fake.batches for r in b.ranges) == [
        ("src/a.ts", 1, 1), ("src/a.ts", 3, 3), ("src/a.ts", 5, 6),
    ]


def test_all_mode_skips_a_covered_file_it_cannot_read(tmp_path, fake):
    [out] = _run(_ctx(tmp_path, changed={}, mode="all"))  # src/a.ts is in the coverage map, not on disk
    assert _state(out) == ("skipped", "no covered lines to mutate")


def test_test_files_are_never_mutated(tmp_path, fake):
    check = "checks/a.check.ts"  # a test file only the [tests] override knows about
    ctx = _ctx(tmp_path, changed={"src/a.ts": {1}, check: {1}, "src/a.test.ts": {1}})
    test_map = {**TEST_MAP, check: {1: [check]}, "src/a.test.ts": {1: [A]}}
    outcomes = _run(ctx, files=("src/a.ts", check, "src/a.test.ts"),
                    coverage=_coverage(test_map=test_map, test_files=(A, check)))
    assert outcomes[-1].status.status == "ran"
    assert {r.file for b in fake.batches for r in b.ranges} == {"src/a.ts"}


def test_setup_failure_skips_with_its_reason(tmp_path, fake):
    fake.setup_error = MutatorUnavailable("could not install Stryker: npm error code ENOTFOUND")
    [out] = _run(_ctx(tmp_path))
    assert _state(out) == ("skipped", "could not install Stryker: npm error code ENOTFOUND")
    assert fake.calls == []


def test_a_setup_crash_propagates(tmp_path, fake):
    fake.setup_error = OSError("disk full")
    with pytest.raises(OSError, match="disk full"):
        _run(_ctx(tmp_path))


def test_one_outcome_per_batch(tmp_path, fake):
    fake.results = {n: survivor_batch(n) for n in (1, 2, 3)}
    outcomes = _run(_ctx(tmp_path, jobs=8))
    assert [(o.status.status, o.status.batches) for o in outcomes] == [
        ("running", {"total": 3, "done": 0, "failed": 0}),
        ("running", {"total": 3, "done": 1, "failed": 0}),
        ("running", {"total": 3, "done": 2, "failed": 0}),
        ("running", {"total": 3, "done": 3, "failed": 0}),
        ("ran", {"total": 3, "done": 3, "failed": 0}),
    ]
    assert outcomes[0].findings == [] and outcomes[-1].findings == []
    per_batch = [o.findings for o in outcomes[1:4]]
    assert all(len(found) == 1 for found in per_batch)
    for [finding] in per_batch:
        line = finding.location.start_line
        assert (finding.rule, finding.evidence.raw_ref) == ("CM-MUT", f"raw/mutation/root-typescript/batch-{line}.json")
    assert sorted(f.location.start_line for [f] in per_batch) == [1, 2, 3]
    final = outcomes[-1].status
    assert final.reason == "0 killed, 3 survived, 0 timed out, 0 no coverage, 0 errors"
    assert final.tool_version == "10.1.1" and outcomes[0].status.tool_version == "10.1.1"
    assert final.duration_s is not None and final.duration_s >= 0


def test_a_batch_carries_its_dismissed_class_strings(tmp_path, fake):
    css = Mutant("m1", "src/a.ts", 1, 3, 1, 12, "StringLiteral", '"flex gap-2"', '""',
                 MutantStatus.SURVIVED, (), (), string_literal=True)
    fake.results = {1: BatchResult([css], "raw/b1.json")}
    started, batch_outcome, final = _run(_ctx(tmp_path, changed={"src/a.ts": {1}}))
    assert batch_outcome.status.batches == {"total": 1, "done": 1, "failed": 0}
    assert batch_outcome.findings == [] and started.dismissed == [] and final.dismissed == []
    assert [(d.rule, d.file, d.line, d.reason) for d in batch_outcome.dismissed] == [
        ("CM-MUT", "src/a.ts", 1, "class-string mutant"),
    ]
    assert final.status.reason.endswith("; 1 dismissed as class strings")


def test_a_failed_batch_does_not_stop_the_others(tmp_path, fake):
    fake.results = {
        1: survivor_batch(1),
        2: BatchResult([], None, "One or more tests failed in the initial test run"),
        3: survivor_batch(3),
    }
    outcomes = _run(_ctx(tmp_path))
    final = outcomes[-1].status
    assert final.status == "ran"
    assert final.reason.endswith("; 1 of 3 batches failed; batch 2: One or more tests failed in the initial test run")
    assert final.batches == {"total": 3, "done": 3, "failed": 1}
    assert sorted(f.location.start_line for o in outcomes for f in o.findings) == [1, 3]


def test_all_batches_failed(tmp_path, fake):
    # Batch 1 finishes last, yet the reason names it: the lowest-numbered failed batch.
    release = threading.Event()
    fake.results = {1: BatchResult([], None, "boom"), 2: BatchResult([], None, "bang")}
    fake.waits = {1: release}
    outcomes = run_mutation(_ctx(tmp_path, changed={"src/a.ts": {1, 3}}), RootFiles(ROOT, ["src/a.ts"]),
                            _coverage(), [])
    first, second = next(outcomes), next(outcomes)
    release.set()
    rest = list(outcomes)
    assert fake.finished == [2, 1]
    assert (first.status.batches, second.status.batches) == (
        {"total": 2, "done": 0, "failed": 0}, {"total": 2, "done": 1, "failed": 1},
    )
    final = rest[-1].status
    assert _state(rest[-1]) == ("failed", "all 2 batches failed; batch 1: boom")
    assert final.batches == {"total": 2, "done": 2, "failed": 2}
    assert final.tool_version == "10.1.1" and final.duration_s is not None


def test_a_batch_exception_counts_as_failed(tmp_path, fake):
    fake.results = {1: RuntimeError("x"), 2: survivor_batch(2)}
    outcomes = _run(_ctx(tmp_path, changed={"src/a.ts": {1, 3}}))
    final = outcomes[-1].status
    assert final.status == "ran"
    assert "batch 1: RuntimeError: x" in final.reason
    assert final.batches == {"total": 2, "done": 2, "failed": 1}


def test_parallel_false_runs_one_batch_at_a_time(tmp_path, fake):
    fake.sleep = 0.05  # gives an overlapping batch the time to show up
    _run(_ctx(tmp_path, jobs=8, parallel=False))
    assert len(fake.calls) == 2  # one slot: at most 2 × 1 batches
    assert all(concurrency == 1 for _, concurrency, _, _ in fake.calls)
    assert all(len(active) == 1 for _, _, _, active in fake.calls)


def test_concurrent_batches_have_distinct_workers(tmp_path, fake):
    fake.barrier = threading.Barrier(3, timeout=WAIT_S)  # all three batches run at once
    outcomes = _run(_ctx(tmp_path, jobs=8))
    assert outcomes[-1].status.batches == {"total": 3, "done": 3, "failed": 0}
    assert all(concurrency == 2 for _, concurrency, _, _ in fake.calls)
    assert len({worker for _, _, worker, _ in fake.calls}) == 3
