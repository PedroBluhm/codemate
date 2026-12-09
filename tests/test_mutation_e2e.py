"""End-to-end mutation runs: real coverage and real Stryker on the Vitest and Jest fixtures."""
from __future__ import annotations

import pytest

from codemate.adapters.stryker import sandbox_dir
from codemate.review import ReviewOptions, review
from tests.helpers import git, make_fixture_repo, npm_ci_or_skip

# (fixture, file, line of the seeded surviving mutant)
CASES = [("ts-vitest", "src/billing.ts", 14), ("js-jest", "src/price.js", 5)]


@pytest.mark.slow
@pytest.mark.parametrize(("fixture", "file", "line"), CASES)
def test_review_reports_the_seeded_surviving_mutant(fixture, file, line, tmp_path):
    repo = make_fixture_repo(fixture, tmp_path)
    npm_ci_or_skip(repo)
    run = review(repo, ReviewOptions(phases={1, 2, 4}, jobs=4))
    phases = {(p.phase, p.tool): p for p in run.read_info().phases}
    mutation = phases[(1, "stryker")]
    assert mutation.status == "ran", mutation.reason
    assert mutation.batches["done"] == mutation.batches["total"] >= 1
    assert phases[(2, "agent")].status == "ran"
    assert any(
        f.rule == "CM-MUT" and f.location.file == file and f.location.start_line == line and f.severity == "high"
        for f in run.read_findings()
    )
    report = (run.dir / "report.md").read_text(encoding="utf-8")
    assert "Surviving mutant" in report
    ignored = git(repo, "status", "--porcelain", "--ignored").splitlines()
    assert set(ignored) <= {"!! .codemate/", "!! node_modules/"}
    # The run's sandbox folder, <tempdir>/codemate/<run id>-<digest>: removed with its last batch.
    assert not sandbox_dir(repo, run.dir.name, "root-typescript", 1).parent.parent.exists()


@pytest.mark.slow
def test_jest_fixture_coverage_reports_the_uncovered_throw(tmp_path):
    repo = make_fixture_repo("js-jest", tmp_path)
    npm_ci_or_skip(repo)
    run = review(repo, ReviewOptions(phases={4}))
    assert any(f.rule == "CM-COV" and f.location.start_line == 3 for f in run.read_findings())
