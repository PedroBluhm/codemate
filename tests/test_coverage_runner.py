from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from codemate.config import Config, TestOverride
from codemate.coverage.runner import run_coverage
from codemate.exec import CompletedCommand, SubprocessExecutor
from codemate.phases.base import PhaseContext
from codemate.scope.git import ChangeSet
from codemate.scope.roots import ProjectRoot
from codemate.slots import CpuSlots
from codemate.store import RunHandle
from tests.helpers import FakeExecutor, make_fixture_repo

ROOT = ProjectRoot("", "python", "pytest")


def _changes(dirty: bool = False) -> ChangeSet:
    return ChangeSet("all", "main", "b", "h", dirty, [], {})


def ctx_with(repo, executor, parallel=True, jobs=4, dirty=False, tests=None) -> PhaseContext:
    config = Config()
    config.mutation.parallel = parallel
    config.tests = tests or {}
    run_dir = repo / ".codemate" / "runs" / "r1"
    run_dir.mkdir(parents=True, exist_ok=True)
    return PhaseContext(repo, RunHandle(run_dir), config, _changes(dirty), executor, jobs)


def _touch(repo: Path, *names: str) -> None:
    for name in names:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")


def _is_pytest(cmd) -> bool:
    return "pytest" in cmd


def _lcov_path(cmd) -> Path:
    arg = next(a for a in cmd if a.startswith("--cov-report=lcov:"))
    return Path(arg.split(":", 1)[1])


def pytest_rule(hits_by_file, returncodes=None, delay=0.0):
    """A fake pytest: writes an LCOV file for the test file named in the command."""
    returncodes = returncodes or {}

    def handler(cmd, cwd):
        test_file = cmd[3]
        if delay:
            time.sleep(delay)
        rc = returncodes.get(test_file, 0)
        hits = hits_by_file.get(test_file)
        if hits is not None:
            body = "".join(f"DA:{n},{c}\n" for n, c in hits.items())
            _lcov_path(cmd).write_text(f"SF:m.py\n{body}end_of_record\n", encoding="utf-8")
        return CompletedCommand(rc, "", "boom\nmore" if rc else "", 0.1)

    return (_is_pytest, handler)


TWO_FILES = {"tests/test_a.py": {1: 1, 2: 1}, "tests/test_b.py": {2: 1, 3: 1}}


def _two_test_files(tmp_path):
    _touch(tmp_path, "tests/test_a.py", "tests/test_b.py")


def test_test_map_from_per_file_lcov(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule(TWO_FILES)])
    res = run_coverage(ctx_with(tmp_path, fake), ROOT)
    assert res.status.status == "ran"
    assert (res.status.phase, res.status.root, res.status.tool) == (4, "", "coverage")
    assert res.test_map["m.py"] == {
        1: ["tests/test_a.py"], 2: ["tests/test_a.py", "tests/test_b.py"], 3: ["tests/test_b.py"],
    }
    assert res.coverage["m.py"] == {1: 1, 2: 2, 3: 1}
    assert all(c[0] == "python" and c[1:3] == ["-m", "pytest"] for c in fake.calls)


def test_nested_root_uses_root_cwd_and_repo_relative_keys(tmp_path):
    _touch(tmp_path, "svc/tests/test_a.py")
    seen = []

    def handler(cmd, cwd):
        seen.append(cwd)
        _lcov_path(cmd).write_text("SF:m.py\nDA:1,1\nend_of_record\n", encoding="utf-8")
        return CompletedCommand(0, "", "", 0.0)

    root = ProjectRoot("svc", "python", "pytest")
    res = run_coverage(ctx_with(tmp_path, FakeExecutor([(_is_pytest, handler)])), root)
    assert seen == [tmp_path / "svc"]
    assert res.status.root == "svc"
    assert res.test_map == {"svc/m.py": {1: ["svc/tests/test_a.py"]}}


def test_no_test_files_is_skipped(tmp_path):
    res = run_coverage(ctx_with(tmp_path, FakeExecutor()), ROOT)
    assert (res.status.status, res.status.reason) == ("skipped", "no test files found")


def test_missing_runner_is_skipped(tmp_path):
    _two_test_files(tmp_path)
    res = run_coverage(ctx_with(tmp_path, FakeExecutor()), ROOT)
    assert res.status.status == "skipped"
    assert res.status.reason.startswith("test runner not available: ")


def test_runs_serially_when_parallel_is_false(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule(TWO_FILES, delay=0.2)])
    run_coverage(ctx_with(tmp_path, fake, parallel=False, jobs=8), ROOT)
    assert fake.max_concurrency == 1


def test_runs_concurrently_when_parallel_is_true(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule(TWO_FILES, delay=0.3)])
    run_coverage(ctx_with(tmp_path, fake, parallel=True, jobs=2), ROOT)
    assert fake.max_concurrency == 2


def test_missing_lcov_skips_with_provider_hint(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule({})])
    res = run_coverage(ctx_with(tmp_path, fake), ROOT)
    assert res.status.status == "skipped"
    assert "coverage provider not installed" in res.status.reason
    assert "pytest-cov" in res.status.reason
    assert res.coverage == {} and res.test_map == {}


def test_all_runs_failing_is_failed(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule({}, returncodes={"tests/test_a.py": 1, "tests/test_b.py": 1})])
    res = run_coverage(ctx_with(tmp_path, fake), ROOT)
    assert (res.status.status, res.status.reason) == ("failed", "tests failed")


def test_timeout_counts_as_a_failed_run(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule({}, returncodes={"tests/test_a.py": 124, "tests/test_b.py": 124})])
    res = run_coverage(ctx_with(tmp_path, fake), ROOT)
    assert res.status.status == "failed"


def test_partial_failure_is_ran_with_reason(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule(TWO_FILES, returncodes={"tests/test_b.py": 1})])
    res = run_coverage(ctx_with(tmp_path, fake), ROOT)
    assert res.status.status == "ran"
    assert res.status.reason == "1 of 2 test files failed; coverage is partial"
    assert res.test_map["m.py"] == {1: ["tests/test_a.py"], 2: ["tests/test_a.py"]}


def test_build_runs_once_in_the_root_and_failure_stops_the_phase(tmp_path):
    _two_test_files(tmp_path)
    builds = []

    def build(cmd, cwd):
        builds.append((cmd, cwd))
        return CompletedCommand(2, "", "\ncompile error: x\nmore", 0.0)

    fake = FakeExecutor([(lambda c: c[0] == "make", build), pytest_rule(TWO_FILES)])
    tests = {"": TestOverride(build="make all")}
    res = run_coverage(ctx_with(tmp_path, fake, tests=tests), ROOT)
    assert builds == [(["make", "all"], tmp_path)]
    assert (res.status.status, res.status.reason) == ("failed", "build failed: compile error: x")
    assert not any(_is_pytest(c) for c in fake.calls)


def test_command_override_is_used(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([(lambda c: c[0] == "uv", pytest_rule(TWO_FILES)[1])])
    tests = {"": TestOverride(command="uv run pytest")}
    # pytest_rule's handler reads the test file at cmd[3], which the override keeps in place.
    res = run_coverage(ctx_with(tmp_path, fake, tests=tests), ROOT)
    assert res.status.status == "ran"
    assert fake.calls[0][:3] == ["uv", "run", "pytest"]


def test_cache_hit_skips_runs(tmp_path):
    _two_test_files(tmp_path)
    first = run_coverage(ctx_with(tmp_path, FakeExecutor([pytest_rule(TWO_FILES)])), ROOT)
    fake = FakeExecutor([pytest_rule(TWO_FILES)])
    second = run_coverage(ctx_with(tmp_path, fake), ROOT)
    assert fake.calls == []
    assert second.status.status == "ran" and second.status.reason == "cached"
    assert second.coverage == first.coverage and second.test_map == first.test_map
    assert list((tmp_path / ".codemate" / "cache").glob("testmap-*.json"))


def test_cache_is_not_used_for_a_dirty_tree(tmp_path):
    _two_test_files(tmp_path)
    run_coverage(ctx_with(tmp_path, FakeExecutor([pytest_rule(TWO_FILES)])), ROOT)
    fake = FakeExecutor([pytest_rule(TWO_FILES)])
    res = run_coverage(ctx_with(tmp_path, fake, dirty=True), ROOT)
    assert len(fake.calls) == 2 and res.status.reason is None
    assert len(list((tmp_path / ".codemate" / "cache").glob("testmap-*.json"))) == 1


def test_cache_key_changes_with_test_files_and_override(tmp_path):
    _two_test_files(tmp_path)
    run_coverage(ctx_with(tmp_path, FakeExecutor([pytest_rule(TWO_FILES)])), ROOT)
    _touch(tmp_path, "tests/test_c.py")
    fake = FakeExecutor([pytest_rule(TWO_FILES)])
    run_coverage(ctx_with(tmp_path, fake), ROOT)
    assert len(fake.calls) == 3
    fake2 = FakeExecutor([pytest_rule(TWO_FILES)])
    run_coverage(ctx_with(tmp_path, fake2, tests={"": TestOverride(python="PY")}), ROOT)
    assert len(fake2.calls) == 3


def test_partial_results_are_not_cached(tmp_path):
    _two_test_files(tmp_path)
    run_coverage(ctx_with(tmp_path, FakeExecutor([pytest_rule(TWO_FILES, returncodes={"tests/test_b.py": 1})])), ROOT)
    fake = FakeExecutor([pytest_rule(TWO_FILES)])
    res = run_coverage(ctx_with(tmp_path, fake), ROOT)
    assert len(fake.calls) == 2 and res.status.reason is None


@pytest.mark.slow
def test_python_fixture_real_coverage(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    ctx = ctx_with(repo, SubprocessExecutor(), tests={"": TestOverride(python=sys.executable)})
    res = run_coverage(ctx, ROOT)
    assert res.status.status == "ran", res.status
    assert "billing/rules.py" in res.coverage
    assert res.test_map["billing/rules.py"]
    assert all(files == ["tests/test_rules.py"] for files in res.test_map["billing/rules.py"].values())


def test_vitest_missing_lcov_hints_at_its_coverage_provider(tmp_path):
    _touch(tmp_path, "src/a.test.ts")
    fake = FakeExecutor([(lambda c: c[0] == "npx", lambda c, cwd: CompletedCommand(0, "", "", 0.0))])
    res = run_coverage(ctx_with(tmp_path, fake), ProjectRoot("", "typescript", "vitest"))
    assert res.status.status == "skipped"
    assert res.status.reason == "coverage provider not installed: @vitest/coverage-v8"


def test_runner_passes_the_adapter_env_to_the_executor(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule(TWO_FILES)])
    run_coverage(ctx_with(tmp_path, fake), ROOT)
    assert len(fake.envs) == 2
    for cmd, env in zip(fake.calls, fake.envs, strict=True):
        out_dir = _lcov_path(cmd).parent
        assert env == {
            "COVERAGE_FILE": str(out_dir / ".coverage"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "CODEMATE_WORKER": env["CODEMATE_WORKER"],
        }


def test_coverage_runs_get_codemate_worker(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule(TWO_FILES, delay=0.1)])
    run_coverage(ctx_with(tmp_path, fake, jobs=2), ROOT)
    assert len(fake.envs) == 2
    for env in fake.envs:
        assert env["CODEMATE_WORKER"] in {"1", "2"}


def test_coverage_processes_respect_the_shared_slots(tmp_path):
    _two_test_files(tmp_path)
    fake = FakeExecutor([pytest_rule(TWO_FILES, delay=0.1)])
    ctx = ctx_with(tmp_path, fake, jobs=4)
    ctx.slots = CpuSlots(1)
    run_coverage(ctx, ROOT)
    assert fake.max_concurrency == 1


def test_coverage_result_lists_repo_relative_test_files(tmp_path):
    _touch(tmp_path, "apps/web/test/a.test.ts")
    fake = FakeExecutor([(lambda c: c[0] == "npx", lambda c, cwd: CompletedCommand(0, "", "", 0.0))])
    res = run_coverage(ctx_with(tmp_path, fake), ProjectRoot("apps/web", "typescript", "vitest"))
    assert res.test_files == ["apps/web/test/a.test.ts"]
