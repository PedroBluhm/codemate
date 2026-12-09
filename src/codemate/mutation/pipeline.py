"""Phase 1: mutate one root's covered lines in parallel batches, one outcome per finished batch."""

from __future__ import annotations

import time
from collections.abc import Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path

from codemate.adapters import ADAPTERS
from codemate.adapters.mutation import (
    Batch,
    BatchResult,
    Mutator,
    MutatorTool,
    MutatorUnavailable,
)
from codemate.coverage.runner import CoverageResult
from codemate.model import Location, PhaseStatus
from codemate.mutation.batches import parallelism, plan_batches
from codemate.mutation.findings import (
    MutationFindings,
    MutationTally,
    mutation_findings,
)
from codemate.phases.base import PhaseContext, PhaseOutcome
from codemate.scope.roots import RootFiles


def _line_count(path: Path) -> int:
    """The number of lines in ``path`` (``\\n``, ``\\r\\n`` or ``\\r`` ends one); 0 when it cannot be read."""
    try:
        return len(path.read_bytes().splitlines())
    except OSError:
        return 0


def _lines_to_mutate(ctx: PhaseContext, rf: RootFiles, coverage: CoverageResult) -> dict[str, set[int]]:
    """The changed lines (in all mode, every line) of the root's source files; test files never.

    Batch planning keeps only the runs of these lines that coverage reached, so in all mode a file
    the coverage run never loaded is not even read.
    """
    adapter = ADAPTERS[rf.root.language]
    tests = set(coverage.test_files)
    sources = [f for f in rf.files if not adapter.is_test_file(f) and f not in tests]
    if ctx.changes.mode == "changed":
        return {f: set(ctx.changes.changed_lines.get(f, set())) for f in sources}
    return {
        f: set(range(1, _line_count(Path(ctx.repo) / f) + 1)) for f in sources if coverage.coverage.get(f)
    }


def _run_one(
    ctx: PhaseContext, rf: RootFiles, mutator: Mutator, tool: MutatorTool, batch: Batch, concurrency: int
) -> BatchResult:
    """Run one batch under the shared CPU budget; a crash is that batch's error, never the phase's."""
    assert ctx.slots is not None
    try:
        with ctx.slots.hold(concurrency) as worker:
            return mutator.run_batch(ctx, rf.root, tool, batch, concurrency, worker)
    except Exception as e:  # noqa: BLE001 - one batch must never stop the others
        return BatchResult([], None, f"{type(e).__name__}: {e}")


def run_mutation(
    ctx: PhaseContext, rf: RootFiles, coverage: CoverageResult, coverage_gaps: Sequence[Location]
) -> Iterator[PhaseOutcome]:
    started = time.monotonic()
    root = rf.root
    mutator = ADAPTERS[root.language].mutator

    def outcome(
        status: str, reason: str | None = None, version: str | None = None,
        batches: dict[str, int] | None = None, found: MutationFindings | None = None,
    ) -> PhaseOutcome:
        ps = PhaseStatus(
            1, root.path, mutator.tool, status, reason, version, time.monotonic() - started,  # type: ignore[arg-type]
            language=root.language, batches=batches,
        )  # fmt: skip
        found = found or MutationFindings()
        return PhaseOutcome(ps, found.findings, found.dismissed)

    skip = mutator.skip_reason(root)
    if skip:
        yield outcome("skipped", skip)
        return
    cov = coverage.status
    if cov.status != "ran":
        yield outcome("skipped", f"needs coverage ({cov.status}: {cov.reason})" if cov.reason
                      else f"needs coverage ({cov.status})")  # fmt: skip
        return

    slots, concurrency = parallelism(ctx.jobs, ctx.config.mutation.parallel)
    batches = plan_batches(_lines_to_mutate(ctx, rf, coverage), coverage.test_map, coverage.coverage, 2 * slots)
    if not batches:
        what = "covered changed lines" if ctx.changes.mode == "changed" else "covered lines"
        yield outcome("skipped", f"no {what} to mutate")
        return
    try:
        tool = mutator.setup(ctx.repo, root, ctx.executor)
    except MutatorUnavailable as e:
        yield outcome("skipped", str(e))
        return

    total = len(batches)
    progress = {"total": total, "done": 0, "failed": 0}
    yield outcome("running", None, tool.version, dict(progress))

    tally = MutationTally()
    errors: dict[int, str] = {}
    pool = ThreadPoolExecutor(max_workers=min(total, slots))
    try:
        futures: dict[Future[BatchResult], Batch] = {
            pool.submit(_run_one, ctx, rf, mutator, tool, batch, concurrency): batch for batch in batches
        }
        for future in as_completed(futures):
            batch, result = futures[future], future.result()
            found = None
            if result.error is not None:
                errors[batch.number] = result.error
                progress["failed"] += 1
            else:
                found = mutation_findings(
                    result.mutants, ctx.changes, root.language, result.raw_ref, coverage_gaps,
                    ctx.config.mutation.class_string_pattern, mutator.tool,
                )  # fmt: skip
                tally.add(found.tally)
            progress["done"] += 1
            yield outcome("running", None, tool.version, dict(progress), found)
    finally:
        # A consumer that stops early (a crash while recording) drops the batches not yet started.
        pool.shutdown(wait=True, cancel_futures=True)

    if not errors:
        yield outcome("ran", tally.summary(), tool.version, progress)
        return
    k = min(errors)  # the lowest-numbered failed batch, whatever order they finished in
    first = f"batch {k}: {errors[k]}"
    if len(errors) == total:
        yield outcome("failed", f"all {total} batches failed; {first}", tool.version, progress)
    else:
        reason = f"{tally.summary()}; {len(errors)} of {total} batches failed; {first}"
        yield outcome("ran", reason, tool.version, progress)
