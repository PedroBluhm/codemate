from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from codemate.adapters import ADAPTERS
from codemate.adapters.mutation import BatchResult, Mutant, MutantStatus
from codemate.cli import main
from codemate.exec import CompletedCommand, SubprocessExecutor
from codemate.review import ReviewOptions, review
from codemate.store import RunStore
from tests.helpers import FakeExecutor, make_fixture_repo, make_repo, npm_ci_or_skip
from tests.test_pipeline import FakeMutator

RUFF = json.loads((Path(__file__).parent / "data" / "ruff.json").read_text(encoding="utf-8"))


def _statuses(handle):
    return {(s.phase, s.tool): s for s in handle.read_info().phases}


def _boom(ctx, rf):
    raise RuntimeError("x")


def _fake_all_ok() -> FakeExecutor:
    return FakeExecutor()  # every external tool answers 127: skipped, never failed


def test_failing_phase_does_not_stop_others(tmp_path, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)
    monkeypatch.setattr("codemate.review.run_lint", _boom)
    h = review(repo, ReviewOptions(), executor=_fake_all_ok())
    statuses = _statuses(h)
    assert statuses[(4, "ruff")].status == "failed"
    assert statuses[(4, "ruff")].reason == "RuntimeError: x"
    assert any(f.rule == "CM-CPLX" for f in h.read_findings())
    assert h.read_info().state == "ended"


def test_lizard_failure_fails_both_its_phases(tmp_path, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)
    monkeypatch.setattr("codemate.review.run_lizard", _boom)
    h = review(repo, ReviewOptions(), executor=_fake_all_ok())
    statuses = _statuses(h)
    assert statuses[(0, "lizard")].reason == statuses[(3, "lizard")].reason == "RuntimeError: x"
    assert statuses[(0, "lizard")].status == statuses[(3, "lizard")].status == "failed"


def test_coverage_failure_still_runs_other_phases(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    ok = CompletedCommand(0, json.dumps(RUFF), "", 0.0)  # F401 on billing/rules.py:2, a changed line
    fake = FakeExecutor([
        (lambda cmd: "pytest" in cmd, lambda cmd, cwd: CompletedCommand(1, "", "FAILED", 0.0)),
        (lambda cmd: "ruff" in cmd, lambda cmd, cwd: ok),
    ])
    h = review(repo, ReviewOptions(), executor=fake)
    cov = _statuses(h)[(4, "coverage")]
    assert cov.status == "failed" and cov.reason == "tests failed"
    rules = {f.rule for f in h.read_findings()}
    assert {"CM-CPLX", "CM-LINT"} <= rules
    assert "coverage" in (h.dir / "report.md").read_text(encoding="utf-8")


def test_placeholder_phases_are_skipped_with_reasons(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    h = review(repo, ReviewOptions(), executor=_fake_all_ok())
    statuses = _statuses(h)
    s = statuses[(5, "codemate")]
    assert (s.status, s.reason, s.root) == ("skipped", "N+1 arrives in M6", None)
    assert (1, "codemate") not in statuses and (2, "codemate") not in statuses  # real statuses now


def test_disabled_phases_are_skipped_and_not_run(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    fake = _fake_all_ok()
    h = review(repo, ReviewOptions(phases={0}), executor=fake)
    statuses = _statuses(h)
    assert statuses[(0, "lizard")].status == "ran"
    for key in [(1, "mutmut"), (2, "agent"), (3, "lizard"), (3, "jscpd"), (4, "coverage"), (4, "ruff")]:
        assert (statuses[key].status, statuses[key].reason) == ("skipped", "disabled")
    assert fake.calls == []
    assert {f.phase for f in h.read_findings()} == {0}


def test_no_roots_records_placeholders(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    (repo / "notes.txt").write_text("x\n", encoding="utf-8")
    h = review(repo, ReviewOptions(base="HEAD"), executor=_fake_all_ok())
    statuses = _statuses(h)
    for phase, tool in [(0, "codemate"), (1, "codemate"), (3, "codemate"), (4, "codemate")]:
        assert statuses[(phase, tool)].reason == "no files to review"
    agent = statuses[(2, "agent")]
    assert (agent.status, agent.reason) == ("skipped", "phase 1 did not run")


def test_orphans_are_recorded_under_phase_0(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    (repo / "loose").mkdir()
    (repo / "loose" / "x.ts").write_text("export const a = 1;\n", encoding="utf-8")
    h = review(repo, ReviewOptions(), executor=_fake_all_ok())
    s = _statuses(h)[(0, "codemate")]
    assert s.status == "skipped" and s.reason == "no project manifest for: loose/x.ts"


def test_cli_review_missing_base_exits_2(tmp_path, capsys):
    repo = make_fixture_repo("py-pytest", tmp_path)
    assert main(["review", "--repo", str(repo), "--base", "nope"]) == 2
    err = capsys.readouterr().err
    assert "nope" in err and "--base" in err


def test_cli_invalid_phases_is_a_usage_error(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["review", "--phases", "a,b"])
    assert exc.value.code == 2


def test_cli_prints_run_directory_last(tmp_path, capsys, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)
    monkeypatch.setattr("codemate.review.SubprocessExecutor", _fake_all_ok)
    assert main(["review", "--repo", str(repo), "--phases", "0"]) == 0
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert Path(last).is_absolute() and (Path(last) / "run.json").exists()


def _git(repo: Path, *args: str) -> list[str]:
    out = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return out.stdout.splitlines()


@pytest.mark.slow
def test_python_fixture_end_to_end(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    (repo / "codemate.toml").write_text(
        f"[tests]\n\"\" = {{ python = '{sys.executable}' }}\n", encoding="utf-8"
    )
    h = review(repo, ReviewOptions(), executor=SubprocessExecutor())
    rules = {f.rule for f in h.read_findings()}
    assert {"CM-CPLX", "CM-PARAMS", "CM-DUP", "CM-COV", "CM-LINT"} <= rules
    assert (h.dir / "report.md").exists() and (h.dir / "report.html").exists()
    assert _git(repo, "status", "--porcelain") == ["?? codemate.toml"]


@pytest.mark.slow
def test_typescript_fixture_end_to_end(tmp_path):
    repo = make_fixture_repo("ts-vitest", tmp_path)
    npm_ci_or_skip(repo)
    h = review(repo, ReviewOptions(), executor=SubprocessExecutor())
    rules = {f.rule for f in h.read_findings()}
    assert {"CM-CPLX", "CM-PARAMS", "CM-DUP", "CM-COV", "CM-LINT"} <= rules
    assert (h.dir / "report.md").exists() and (h.dir / "report.html").exists()
    assert _git(repo, "status", "--porcelain") == []



def test_lizard_is_not_run_when_phases_0_and_3_are_disabled(tmp_path, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)
    calls = []
    monkeypatch.setattr("codemate.review.run_lizard", lambda ctx, rf: calls.append(rf) or [])
    h = review(repo, ReviewOptions(phases={4}), executor=_fake_all_ok())
    assert calls == []
    statuses = _statuses(h)
    for key in [(0, "lizard"), (3, "lizard")]:
        assert (statuses[key].status, statuses[key].reason) == ("skipped", "disabled")


def test_a_second_run_does_not_review_the_first_runs_output(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    review(repo, ReviewOptions(phases={0}), executor=_fake_all_ok())
    h = review(repo, ReviewOptions(phases={0}), executor=_fake_all_ok())
    changes = h.read_json("changes.json")
    assert h.read_info().dirty is False and changes["dirty"] is False
    assert not any(".codemate" in f for f in [*changes["files"], *changes["changed_lines"]])
    assert _git(repo, "status", "--porcelain") == []


def test_cli_review_from_a_subdirectory_reviews_the_whole_repo(tmp_path, capsys, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)
    monkeypatch.setattr("codemate.review.SubprocessExecutor", _fake_all_ok)
    monkeypatch.chdir(repo / "billing")
    assert main(["review", "--phases", "0"]) == 0
    run_dir = Path(capsys.readouterr().out.strip().splitlines()[-1])
    assert run_dir.parent.parent == (repo / ".codemate").resolve()
    assert not (repo / "billing" / ".codemate").exists()
    h = RunStore(repo).resolve()
    assert h.read_info().roots == [{"path": "", "language": "python", "test_runner": "pytest"}]
    assert any(f.rule == "CM-CPLX" and f.location.file == "billing/rules.py" for f in h.read_findings())


@pytest.mark.parametrize(("kind", "message"), [("missing", "does not exist"), ("plain", "not a git repository")])
def test_cli_review_outside_a_git_repo_exits_2(tmp_path, capsys, kind, message):
    target = tmp_path / "nope" if kind == "missing" else tmp_path
    assert main(["review", "--repo", str(target)]) == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / ".codemate").exists()


def _write_lcov(directory: Path, source: str, hits: dict[int, int]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    body = "".join(f"DA:{n},{c}\n" for n, c in hits.items())
    (directory / "lcov.info").write_text(f"SF:{source}\n{body}end_of_record\n", encoding="utf-8")


def _two_language_root_executor() -> FakeExecutor:
    def pytest_run(cmd, cwd):
        out = next(a for a in cmd if a.startswith("--cov-report=lcov:")).split(":", 1)[1]
        _write_lcov(Path(out).parent, "a.py", {1: 1, 2: 0})
        return CompletedCommand(0, "", "", 0.0)

    def vitest_run(cmd, cwd):
        out = next(a for a in cmd if a.startswith("--coverage.reportsDirectory="))
        _write_lcov(Path(out.split("=", 1)[1]), "b.ts", {1: 1, 2: 0, 3: 1})
        return CompletedCommand(0, "", "", 0.0)

    def jscpd_run(cmd, cwd):
        out = Path(cmd[cmd.index("--output") + 1])
        pair = {
            "firstFile": {"name": "a.py", "start": 1, "end": 2},
            "secondFile": {"name": "b.ts", "start": 1, "end": 3},
            "lines": 2, "tokens": 60,
        }
        (out / "jscpd-report.json").write_text(json.dumps({"duplicates": [pair]}), encoding="utf-8")
        return CompletedCommand(0, "", "", 0.0)

    return FakeExecutor([
        (lambda cmd: "pytest" in cmd, pytest_run),
        (lambda cmd: "vitest" in cmd, vitest_run),
        (lambda cmd: "jscpd@4" in cmd, jscpd_run),
    ])


def test_python_and_typescript_roots_in_one_directory_stay_apart(tmp_path):
    from tests.helpers import make_repo

    base = {
        "pyproject.toml": "[project]\nname = 'x'\n",
        "package.json": json.dumps({"devDependencies": {"vitest": "1"}}),
        "a.py": "def f(x):\n    return x + 1\n",
        "tests/test_a.py": "def test_f():\n    pass\n",
        "b.ts": "export function f(x: number): number {\n  return x + 1;\n}\n",
        "b.test.ts": "export {};\n",
    }
    head = {"a.py": "def f(x):\n    return x + 2\n",
            "b.ts": "export function f(x: number): number {\n  return x + 2;\n}\n"}
    repo = make_repo(tmp_path, base, head)
    fake = _two_language_root_executor()
    h = review(repo, ReviewOptions(), executor=fake)

    info = h.read_info()
    assert [(r["path"], r["language"]) for r in info.roots] == [("", "python"), ("", "typescript")]
    for phase, tool in [(0, "lizard"), (3, "lizard"), (3, "jscpd"), (4, "coverage")]:
        rows = [p for p in info.phases if (p.phase, p.tool) == (phase, tool)]
        assert sorted(p.language for p in rows) == ["python", "typescript"], (phase, tool, rows)
        assert all(p.root == "" and p.status == "ran" for p in rows), rows
    for kind in ("coverage", "jscpd"):
        assert len(list((h.dir / "raw" / kind).iterdir())) == 2, kind

    findings = h.read_findings()
    ids = [f.id for f in findings]
    assert len(ids) == len(set(ids)), ids
    assert {f.location.file for f in findings if f.rule == "CM-COV"} == {"a.py", "b.ts"}
    [dup] = [f for f in findings if f.rule == "CM-DUP"]
    assert dup.location.file == "a.py" and dup.language == "python"

    md = (h.dir / "report.md").read_text(encoding="utf-8")
    assert "| . (python) | coverage | ran |" in md and "| . (typescript) | coverage | ran |" in md


def _phase_states(handle) -> list[tuple[int, str, str | None]]:
    return [(p.phase, p.status, p.reason) for p in handle.read_info().phases if p.root is not None]


def test_a_failure_while_recording_fails_the_phase_and_still_ends_the_run(tmp_path, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)

    def broken(self, outcome):
        raise OSError("disk full")

    monkeypatch.setattr("codemate.review._Recorder.record", broken)
    h = review(repo, ReviewOptions(phases={0, 3}), executor=_fake_all_ok())
    states = _phase_states(h)
    assert {(phase, status) for phase, status, _ in states} == {
        (0, "failed"), (1, "skipped"), (3, "failed"), (4, "skipped"),
    }
    assert all(reason == "OSError: disk full" for _, status, reason in states if status == "failed")
    assert h.read_info().state == "ended" and (h.dir / "report.md").exists()


def test_statuses_left_pending_by_a_crashed_task_are_failed_when_the_run_ends(tmp_path, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)

    def escaped(self, keys, fn):
        raise RuntimeError("worker died")

    monkeypatch.setattr("codemate.review._Recorder.guarded", escaped)
    h = review(repo, ReviewOptions(), executor=_fake_all_ok())
    states = _phase_states(h)
    assert states and all(s[1:] == ("failed", "RuntimeError: worker died") for s in states), states
    assert h.read_info().state == "ended"


def test_an_error_before_the_phases_start_still_ends_the_run(tmp_path, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)

    def broken(ctx, rf):
        raise RuntimeError("no tasks")

    monkeypatch.setattr("codemate.review._root_tasks", broken)
    with pytest.raises(RuntimeError):
        review(repo, ReviewOptions(), executor=_fake_all_ok())
    assert RunStore(repo).resolve().read_info().state == "ended"


@pytest.mark.parametrize("jobs", ["0", "-1", "x"])
def test_cli_jobs_below_one_is_a_usage_error_before_any_run(tmp_path, jobs):
    repo = make_fixture_repo("py-pytest", tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["review", "--repo", str(repo), "--jobs", jobs])
    assert exc.value.code == 2 and not (repo / ".codemate").exists()


def test_config_jobs_below_one_exits_2_before_any_run(tmp_path, capsys):
    repo = make_fixture_repo("py-pytest", tmp_path)
    (repo / "codemate.toml").write_text("jobs = 0\n", encoding="utf-8")
    assert main(["review", "--repo", str(repo)]) == 2
    assert "jobs" in capsys.readouterr().err and not (repo / ".codemate").exists()


# -- phase 1 (mutation) and phase 2 (agent triage) ---------------------------------------------

_B_TS = "export function f(x: number): number {\n  return x + 1;\n}\n"


def _ts_repo(tmp_path: Path) -> Path:
    """A vitest root whose only change is line 2 of b.ts."""
    base = {
        "package.json": json.dumps({"devDependencies": {"vitest": "1"}}),
        "b.ts": _B_TS,
        "b.test.ts": "export {};\n",
    }
    return make_repo(tmp_path, base, {"b.ts": _B_TS.replace("x + 1", "x + 2")})


def _vitest_covers_b() -> FakeExecutor:
    def vitest_run(cmd, cwd):
        out = next(a for a in cmd if a.startswith("--coverage.reportsDirectory="))
        _write_lcov(Path(out.split("=", 1)[1]), "b.ts", {1: 1, 2: 1, 3: 1})
        return CompletedCommand(0, "", "", 0.0)

    return FakeExecutor([(lambda cmd: "vitest" in cmd, vitest_run)])


def test_a_test_file_only_the_tests_override_names_gets_no_coverage_finding(tmp_path):
    check = "checks/b.check.ts"  # not a test file by the runner's own globs
    base = {
        "package.json": json.dumps({"devDependencies": {"vitest": "1"}}),
        "codemate.toml": '[tests]\n"." = { files = ["checks/*.check.ts"] }\n',
        "b.ts": _B_TS,
        check: "import { f } from '../b';\nexport {};\n",
    }
    head = {"b.ts": _B_TS.replace("x + 1", "x + 2"), check: "import { f } from '../b';\nf(1);\nexport {};\n"}
    repo = make_repo(tmp_path, base, head)

    def vitest_run(cmd, cwd):
        out = Path(next(a for a in cmd if a.startswith("--coverage.reportsDirectory=")).split("=", 1)[1])
        out.mkdir(parents=True, exist_ok=True)
        records = [("b.ts", {1: 1, 2: 1, 3: 1}), (check, {1: 1, 2: 0, 3: 1})]  # line 2 of the check: uncovered
        text = "".join(f"SF:{f}\n" + "".join(f"DA:{n},{c}\n" for n, c in h.items()) + "end_of_record\n"
                       for f, h in records)
        (out / "lcov.info").write_text(text, encoding="utf-8")
        return CompletedCommand(0, "", "", 0.0)

    h = review(repo, ReviewOptions(phases={4}), executor=FakeExecutor([(lambda cmd: "vitest" in cmd, vitest_run)]))
    assert _statuses(h)[(4, "coverage")].status == "ran"
    assert [f.location.file for f in h.read_findings() if f.rule == "CM-COV"] == []


def _b_mutant(id: str, status: MutantStatus, mutator: str = "ArithmeticOperator", original: str = "x + 2") -> Mutant:
    string_literal = mutator == "StringLiteral"  # what the Stryker adapter flags
    return Mutant(id, "b.ts", 2, 10, 2, 15, mutator, original, "x - 2", status, (), (), string_literal=string_literal)


@pytest.fixture
def fake_mutator(monkeypatch) -> FakeMutator:
    fake = FakeMutator()
    monkeypatch.setattr(ADAPTERS["typescript"], "mutator", fake)
    return fake


def test_review_records_cm_mut_and_settles_phase_2(tmp_path, fake_mutator):
    css = _b_mutant("2", MutantStatus.SURVIVED, "StringLiteral", '"flex"')
    fake_mutator.results = {1: BatchResult([_b_mutant("1", MutantStatus.SURVIVED), css], "raw/b1.json")}
    h = review(_ts_repo(tmp_path), ReviewOptions(), executor=_vitest_covers_b())
    statuses = _statuses(h)
    assert statuses[(4, "coverage")].status == "ran"
    mut = statuses[(1, "stryker")]
    assert (mut.status, mut.batches, mut.tool_version) == ("ran", {"total": 1, "done": 1, "failed": 0}, "10.1.1")
    agent = statuses[(2, "agent")]
    assert (agent.status, agent.reason, agent.root) == ("ran", "surviving mutants are triaged by the agent", None)
    [cm_mut] = [f for f in h.read_findings() if f.rule == "CM-MUT"]
    assert (cm_mut.location.file, cm_mut.location.start_line) == ("b.ts", 2)
    assert [(d.file, d.line, d.reason) for d in h.read_dismissed()] == [("b.ts", 2, "class-string mutant")]
    assert [b.test_files for b in fake_mutator.batches] == [("b.test.ts",)]


def test_phase_1_disabled_means_phase_2_needs_it(tmp_path, fake_mutator):
    h = review(_ts_repo(tmp_path), ReviewOptions(phases={0, 2, 3, 4}), executor=_vitest_covers_b())
    statuses = _statuses(h)
    assert statuses[(4, "coverage")].status == "ran"
    assert (statuses[(1, "stryker")].status, statuses[(1, "stryker")].reason) == ("skipped", "disabled")
    assert (statuses[(2, "agent")].status, statuses[(2, "agent")].reason) == ("skipped", "needs phase 1")
    assert fake_mutator.setup_calls == 0 and fake_mutator.calls == []


def test_python_root_mutation_waits_for_m4(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    h = review(repo, ReviewOptions(), executor=_fake_all_ok())
    statuses = _statuses(h)
    mut = statuses[(1, "mutmut")]
    assert (mut.status, mut.reason, mut.root, mut.language) == (
        "skipped", "Python mutation testing arrives in M4", "", "python",
    )
    agent = statuses[(2, "agent")]
    assert (agent.status, agent.reason) == ("skipped", "phase 1 did not run")


@pytest.mark.parametrize(("phases", "kept"), [({1, 4}, True), ({1}, False)])
def test_partial_coverage_finding_dropped_when_phase_4_disabled(tmp_path, fake_mutator, phases, kept):
    unreached = _b_mutant("2", MutantStatus.NO_COVERAGE)  # on a line LCOV calls covered: a partial CM-COV
    fake_mutator.results = {1: BatchResult([_b_mutant("1", MutantStatus.SURVIVED), unreached], "raw/b1.json")}
    h = review(_ts_repo(tmp_path), ReviewOptions(phases=phases), executor=_vitest_covers_b())
    assert _statuses(h)[(1, "stryker")].status == "ran"
    assert sorted(f.rule for f in h.read_findings()) == (["CM-COV", "CM-MUT"] if kept else ["CM-MUT"])


def test_a_mutator_setup_crash_fails_phase_1_only(tmp_path, fake_mutator):
    fake_mutator.setup_error = OSError("disk full")
    h = review(_ts_repo(tmp_path), ReviewOptions(), executor=_vitest_covers_b())
    statuses = _statuses(h)
    assert statuses[(4, "coverage")].status == "ran"
    assert (statuses[(1, "stryker")].status, statuses[(1, "stryker")].reason) == ("failed", "OSError: disk full")
    assert (statuses[(2, "agent")].status, statuses[(2, "agent")].reason) == ("skipped", "phase 1 did not run")
    assert h.read_info().state == "ended"


def test_a_crash_after_phase_1_started_fails_it_with_the_error(tmp_path, fake_mutator, monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("bad mutant")

    monkeypatch.setattr("codemate.mutation.pipeline.mutation_findings", broken)
    fake_mutator.results = {1: BatchResult([_b_mutant("1", MutantStatus.SURVIVED)], "raw/b1.json")}
    h = review(_ts_repo(tmp_path), ReviewOptions(), executor=_vitest_covers_b())
    s = _statuses(h)[(1, "stryker")]
    assert (s.status, s.reason) == ("failed", "ValueError: bad mutant")
