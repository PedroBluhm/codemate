from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from codemate.config import Config
from codemate.exec import CompletedCommand, SubprocessExecutor
from codemate.model import Scope, Severity, finding_id
from codemate.phases.base import PhaseContext
from codemate.phases.duplication import parse_jscpd, run_jscpd
from codemate.scope.git import ChangeSet
from codemate.scope.roots import ProjectRoot, RootFiles
from codemate.store import RunHandle
from tests.helpers import FakeExecutor, make_fixture_repo

DATA = Path(__file__).parent / "data"
REPORT = json.loads(DATA.joinpath("jscpd-report.json").read_text(encoding="utf-8"))
ROOT = RootFiles(ProjectRoot("", "typescript", "vitest"), ["src/billing.ts", "src/report.ts"])
# The recorded duplicate: src/billing.ts 57-75 against src/report.ts 7-25.


def _changes(mode: str, changed: dict[str, set[int]] | None = None) -> ChangeSet:
    changed = changed or {}
    return ChangeSet(mode, "main", "b", "h", False, sorted(changed), changed)  # type: ignore[arg-type]


def _ctx(repo: Path, executor, changes: ChangeSet, config: Config | None = None) -> PhaseContext:
    run_dir = repo / ".codemate" / "runs" / "r1"
    run_dir.mkdir(parents=True, exist_ok=True)
    return PhaseContext(repo, RunHandle(run_dir), config or Config(), changes, executor, 2)


def _jscpd_rule(report: dict | None = REPORT, returncode: int = 0):
    def handler(cmd, cwd):
        if report is not None:
            out = Path(cmd[cmd.index("--output") + 1])
            out.mkdir(parents=True, exist_ok=True)
            (out / "jscpd-report.json").write_text(json.dumps(report), encoding="utf-8")
        return CompletedCommand(returncode, "", "boom\n" if returncode else "", 0.1)

    return (lambda cmd: "jscpd@4" in cmd, handler)


def test_parse_recorded_report_finds_seeded_duplicate(tmp_path):
    dups = parse_jscpd(REPORT, tmp_path, tmp_path)
    assert len(dups) == 1
    d = dups[0]
    assert {d.a.file, d.b.file} == {"src/billing.ts", "src/report.ts"}
    assert (d.a.file, d.a.start_line, d.a.end_line) == ("src/billing.ts", 57, 75)
    assert (d.b.file, d.b.start_line, d.b.end_line) == ("src/report.ts", 7, 25)
    assert d.lines >= 15 and d.tokens >= 50


def test_parse_resolves_paths_against_cwd_and_drops_outside_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)

    def side(name: str) -> dict:
        return {"name": name, "start": 1, "end": 20}

    report = {
        "duplicates": [
            {"lines": 20, "tokens": 90, "firstFile": side("src/a.ts"), "secondFile": side("src/b.ts")},
            {"lines": 20, "tokens": 90, "firstFile": side("src/a.ts"), "secondFile": side("../../x/c.ts")},
        ]
    }
    dups = parse_jscpd(report, repo, repo / "pkg")
    assert len(dups) == 1
    assert dups[0].a.file == "pkg/src/a.ts" and dups[0].b.file == "pkg/src/b.ts"


def test_all_mode_reports_every_pair_located_at_a(tmp_path):
    fake = FakeExecutor([_jscpd_rule()])
    out = run_jscpd(_ctx(tmp_path, fake, _changes("all")), ROOT)
    assert out.status.status == "ran" and out.status.phase == 3 and out.status.tool == "jscpd"
    (f,) = out.findings
    assert f.rule == "CM-DUP" and f.phase == 3 and f.severity == Severity.MEDIUM
    assert f.language == "typescript"
    assert (f.location.file, f.location.start_line, f.location.end_line) == ("src/billing.ts", 57, 75)
    assert f.title == "Duplicated code (19 lines) with src/report.ts:7"
    assert f.id == finding_id("CM-DUP", "src/billing.ts", 57, "src/report.ts:7")
    assert f.evidence.tool == "jscpd"
    assert f.evidence.details == {
        "other": {"file": "src/report.ts", "start_line": 7, "end_line": 25},
        "lines": 19,
        "tokens": 250,
    }


def test_command_scans_whole_root_with_threshold_and_ignores(tmp_path):
    config = Config(ignore=["gen/**"])
    config.thresholds.duplication_min_tokens = 70
    fake = FakeExecutor([_jscpd_rule()])
    run_jscpd(_ctx(tmp_path, fake, _changes("all"), config), ROOT)
    (cmd,) = fake.calls
    assert cmd[:3] == ["npx", "--yes", "jscpd@4"] and cmd[-1] == "."
    assert cmd[cmd.index("--min-tokens") + 1] == "70"
    assert cmd[cmd.index("--ignore") + 1] == (
        "gen/**,**/node_modules/**,**/.venv/**,**/dist/**,**/.codemate/**"
    )
    assert cmd[cmd.index("--reporters") + 1] == "json" and "--silent" in cmd
    assert "jscpd" in Path(cmd[cmd.index("--output") + 1]).parts


def test_changed_mode_keeps_pairs_touching_changed_lines_on_changed_side(tmp_path):
    def run(changed):
        fake = FakeExecutor([_jscpd_rule()])
        return run_jscpd(_ctx(tmp_path, fake, _changes("changed", changed)), ROOT).findings

    # only the report.ts side changed: located there, billing.ts is the other side
    (f,) = run({"src/report.ts": {10}})
    assert (f.location.file, f.location.start_line) == ("src/report.ts", 7)
    assert f.scope == Scope.CHANGED_LINES
    assert f.title == "Duplicated code (19 lines) with src/billing.ts:57"
    assert f.evidence.details["other"] == {"file": "src/billing.ts", "start_line": 57, "end_line": 75}

    # only the billing.ts side changed
    (f,) = run({"src/billing.ts": {60}})
    assert (f.location.file, f.location.start_line) == ("src/billing.ts", 57)

    # both sides changed: one finding, on the side that sorts first
    (f,) = run({"src/billing.ts": {60}, "src/report.ts": {10}})
    assert (f.location.file, f.location.start_line) == ("src/billing.ts", 57)
    assert f.evidence.details["other"]["file"] == "src/report.ts"

    # changed lines outside both ranges: nothing
    assert run({"src/billing.ts": {1, 2}, "src/report.ts": {1}}) == []
    assert run({}) == []


def test_missing_npx_skips_with_reason(tmp_path):
    out = run_jscpd(_ctx(tmp_path, FakeExecutor(), _changes("all")), ROOT)
    assert out.status.status == "skipped"
    assert out.status.reason.startswith("npx not found")
    assert out.findings == []


def test_jscpd_failure_and_missing_report_are_failed(tmp_path):
    failed = run_jscpd(
        _ctx(tmp_path, FakeExecutor([_jscpd_rule(None, returncode=2)]), _changes("all")), ROOT
    )
    assert failed.status.status == "failed" and "boom" in failed.status.reason
    silent = run_jscpd(
        _ctx(tmp_path, FakeExecutor([_jscpd_rule(None)]), _changes("all")), ROOT
    )
    assert silent.status.status == "failed" and "report" in silent.status.reason


@pytest.mark.slow
def test_real_jscpd_on_ts_fixture(tmp_path):
    if shutil.which("npx") is None:
        pytest.skip("Node.js (npx) not available")
    repo = make_fixture_repo("ts-vitest", tmp_path)
    ctx = _ctx(repo, SubprocessExecutor(), _changes("all"))
    out = run_jscpd(ctx, ROOT)
    assert out.status.status == "ran", out.status
    (f,) = out.findings
    assert {f.location.file, f.evidence.details["other"]["file"]} == {
        "src/billing.ts",
        "src/report.ts",
    }
    assert f.evidence.details["lines"] >= 15 and f.evidence.details["tokens"] >= 50
