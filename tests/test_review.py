from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from codemate.cli import main
from codemate.exec import CompletedCommand, SubprocessExecutor
from codemate.review import ReviewOptions, review
from codemate.store import RunStore
from tests.helpers import FakeExecutor, make_fixture_repo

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
    expected = {1: "mutation testing arrives in M2", 2: "needs phase 1", 5: "N+1 arrives in M6"}
    for phase, reason in expected.items():
        s = statuses[(phase, "codemate")]
        assert (s.status, s.reason, s.root) == ("skipped", reason, None)


def test_disabled_phases_are_skipped_and_not_run(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    fake = _fake_all_ok()
    h = review(repo, ReviewOptions(phases={0}), executor=fake)
    statuses = _statuses(h)
    assert statuses[(0, "lizard")].status == "ran"
    for key in [(3, "lizard"), (3, "jscpd"), (4, "coverage"), (4, "ruff")]:
        assert (statuses[key].status, statuses[key].reason) == ("skipped", "disabled")
    assert fake.calls == []
    assert {f.phase for f in h.read_findings()} == {0}


def test_no_roots_records_placeholders(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    (repo / "notes.txt").write_text("x\n", encoding="utf-8")
    h = review(repo, ReviewOptions(base="HEAD"), executor=_fake_all_ok())
    statuses = _statuses(h)
    for phase, tool in [(0, "codemate"), (3, "codemate"), (4, "codemate")]:
        assert statuses[(phase, tool)].reason == "no files to review"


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
    if shutil.which("npx") is None or shutil.which("npm") is None:
        pytest.skip("npm/npx not installed")
    repo = make_fixture_repo("ts-vitest", tmp_path)
    subprocess.run(["npm", "ci"], cwd=repo, check=True, capture_output=True, shell=sys.platform == "win32")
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
