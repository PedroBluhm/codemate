"""Agent-facing commands: findings, show, annotate, add-finding, render, status."""
from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

import pytest

from codemate import cli
from codemate.cli import _wait_seconds, main
from codemate.model import (
    Evidence,
    Finding,
    Location,
    PhaseStatus,
    RunInfo,
    Scope,
    Severity,
)
from codemate.scope.git import ChangeSet
from codemate.store import RunStore
from tests.helpers import new_run_in

SRC = "".join(f"line{i}\n" for i in range(1, 41))


def _finding(id, rule, sev, file, line, scope, title="t", details=None, end=None):
    return Finding(
        id, 0, rule, sev, "python", Location(file, line, end or line), scope, title,
        f"message for {id}", Evidence("lizard", None, details or {}),
    )


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "pkg" / "a.py").write_text(SRC, encoding="utf-8")
    (root / "pkg" / "b.py").write_text(SRC, encoding="utf-8")
    info = RunInfo("run1", "ended", "changed", "main", "a" * 40, "b" * 40, False, [], [])
    handle = RunStore(root).create_run(info)
    handle.write_json(
        "changes.json",
        ChangeSet("changed", "main", "a" * 40, "b" * 40, False, ["pkg/a.py"], {"pkg/a.py": {19, 20}}).to_dict(),
    )
    handle.append_findings([
        _finding("CM-CPLX-00000001", "CM-CPLX", Severity.HIGH, "pkg/a.py", 20, Scope.CHANGED_LINES,
                 "Complexity 14", {"ccn": 14, "nloc": 20, "params": 2}),
        _finding("CM-CPLX-00000002", "CM-CPLX", Severity.MEDIUM, "pkg/a.py", 3, Scope.CHANGED_FILE, details={"ccn": 11, "nloc": 9, "params": 1}),
        _finding("CM-LONG-00000003", "CM-LONG", Severity.LOW, "pkg/b.py", 5, Scope.UNCHANGED, details={"ccn": 1, "nloc": 1, "params": 1}),
        _finding("CM-LINT-00000004", "CM-LINT", Severity.MEDIUM, "pkg/b.py", 9, Scope.UNCHANGED, details={"ccn": 1, "nloc": 1, "params": 1}),
        _finding("CM-DUP-00000005", "CM-DUP", Severity.MEDIUM, "pkg/a.py", 19, Scope.CHANGED_LINES,
                 "Dup", {"other": {"file": "pkg/b.py", "start_line": 30, "end_line": 31}, "lines": 2}, end=20),
    ])
    return root


def _run(repo, capsys, *args):
    code = main([args[0], "--repo", str(repo), *args[1:]])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def _config(repo, n):
    (repo / "codemate.toml").write_text(f"[agent]\nmax_annotations = {n}\n", encoding="utf-8")


def test_findings_lists_all_in_sort_order_without_footer(repo, capsys):
    code, out, _ = _run(repo, capsys, "findings")
    ids = [line.split("  ")[0] for line in out.splitlines()]
    assert code == 0
    assert ids == ["CM-CPLX-00000001", "CM-DUP-00000005", "CM-CPLX-00000002",
                   "CM-LINT-00000004", "CM-LONG-00000003"]
    assert out.splitlines()[0] == "CM-CPLX-00000001  high  changed_lines  pkg/a.py:20  Complexity 14"


def test_min_severity_filters(repo, capsys):
    _, out, _ = _run(repo, capsys, "findings", "--min-severity", "medium")
    assert "CM-LONG-00000003" not in out and "CM-LINT-00000004" in out


def test_pending_respects_budget(repo, capsys):
    _config(repo, 3)
    assert _run(repo, capsys, "annotate", "CM-CPLX-00000001", "--verdict", "noise", "--why", "w")[0] == 0
    code, out, _ = _run(repo, capsys, "findings", "--pending")
    lines = out.splitlines()
    assert code == 0 and len(lines) == 3
    assert "CM-CPLX-00000001" not in out
    assert lines[-1] == "# 2 pending shown, 2 more beyond the annotation budget"


def test_pending_footer_when_all_fit_and_when_budget_used(repo, capsys):
    _, out, _ = _run(repo, capsys, "findings", "--pending")
    assert out.splitlines()[-1] == "# 5 pending"
    _config(repo, 1)
    _run(repo, capsys, "annotate", "CM-CPLX-00000001", "--verdict", "noise", "--why", "w")
    _, out, _ = _run(repo, capsys, "findings", "--pending")
    assert out.splitlines() == ["# annotation budget used up (1)"]


def test_unknown_run_exits_2(repo, capsys):
    code, _, err = _run(repo, capsys, "findings", "--run", "nope")
    assert code == 2 and err.strip() == "no run found: nope"


def test_show_marks_changed_lines_and_includes_evidence(repo, capsys):
    code, out, _ = _run(repo, capsys, "show", "CM-CPLX-00000001")
    assert code == 0
    assert out.splitlines()[0] == "CM-CPLX-00000001  CM-CPLX  high  changed_lines"
    assert "pkg/a.py:20" in out
    assert "> 20  line20" in out and "> 19  line19" in out
    assert "  18  line18" in out and "line10" in out and "line9" not in out and "line30" in out
    assert '"ccn": 14' in out


def test_show_dup_includes_other_location(repo, capsys):
    _, out, _ = _run(repo, capsys, "show", "CM-DUP-00000005")
    assert "pkg/b.py:30-31" in out and "line40" in out


def test_show_missing_file(repo, capsys):
    (repo / "pkg" / "b.py").unlink()
    _, out, _ = _run(repo, capsys, "show", "CM-LONG-00000003")
    assert "(file not found: pkg/b.py)" in out


def test_show_unknown_id_exits_2(repo, capsys):
    code, _, err = _run(repo, capsys, "show", "CM-X-1")
    assert code == 2 and err.strip() == "unknown finding CM-X-1"


def test_annotate_relevant_requires_fix(repo, capsys):
    code, _, err = _run(repo, capsys, "annotate", "CM-CPLX-00000001", "--verdict", "relevant", "--why", "w")
    assert code == 2 and err
    assert RunStore(repo).resolve().read_annotations() == {}


def test_annotate_appends_with_overrides(repo, capsys):
    code, *_ = _run(repo, capsys, "annotate", "CM-CPLX-00000001", "--verdict", "relevant",
                    "--why", "w", "--fix", "f", "--severity", "low", "--location", "pkg/a.py:25")
    a = RunStore(repo).resolve().read_annotations()["CM-CPLX-00000001"]
    assert code == 0 and a.fix == "f" and a.severity_override == Severity.LOW
    assert a.location_override == Location("pkg/a.py", 25, 25) and a.created_at.endswith("+00:00")


def test_annotate_unknown_id_and_bad_location_exit_2(repo, capsys):
    assert _run(repo, capsys, "annotate", "nope", "--verdict", "noise", "--why", "w")[0] == 2
    assert _run(repo, capsys, "annotate", "CM-CPLX-00000001", "--verdict", "noise", "--why", "w",
                "--location", "pkg/a.py:x")[0] == 2


def test_add_finding_rejects_tool_rules_and_missing_file(repo, capsys):
    base = ["--line", "3", "--title", "t", "--why", "w", "--fix", "f"]
    assert _run(repo, capsys, "add-finding", "--rule", "CM-CPLX", "--file", "pkg/a.py", *base)[0] == 2
    assert _run(repo, capsys, "add-finding", "--rule", "CM-CONV", "--file", "pkg/zzz.py", *base)[0] == 2


def test_add_finding_classifies_scope_and_self_annotates(repo, capsys):
    code, out, _ = _run(repo, capsys, "add-finding", "--rule", "CM-SMELL-AI", "--file", "pkg\\a.py",
                        "--line", "18", "--end-line", "19", "--title", "God method", "--why", "w", "--fix", "f")
    fid = out.strip()
    handle = RunStore(repo).resolve()
    [f] = handle.read_agent_findings()
    assert code == 0 and f.id == fid and f.origin == "agent" and f.phase == 3
    assert f.scope == Scope.CHANGED_LINES and f.severity == Severity.MEDIUM
    assert f.location == Location("pkg/a.py", 18, 19)
    assert handle.read_annotations()[fid].verdict == "relevant"
    _, out, _ = _run(repo, capsys, "findings", "--pending")
    assert fid not in out


def test_render_prints_both_paths(repo, capsys):
    code, out, _ = _run(repo, capsys, "render")
    md, html = out.splitlines()
    assert code == 0 and Path(md).name == "report.md" and Path(html).name == "report.html"
    assert Path(md).is_absolute() and Path(md).exists() and Path(html).exists()


def test_add_finding_rejects_paths_outside_repo(repo, capsys):
    (repo.parent / "outside.py").write_text("x\n", encoding="utf-8")
    base = ["--rule", "CM-CONV", "--line", "1", "--title", "t", "--why", "w", "--fix", "f"]
    for bad in ("../outside.py", str(repo.parent / "outside.py")):
        code, _, err = _run(repo, capsys, "add-finding", "--file", bad, *base)
        assert code == 2 and "outside the repo" in err
    assert RunStore(repo).resolve().read_agent_findings() == []


def test_annotate_rejects_location_outside_repo(repo, capsys):
    code, _, err = _run(repo, capsys, "annotate", "CM-CPLX-00000001", "--verdict", "noise",
                        "--why", "w", "--location", "../x.py:3")
    assert code == 2 and "outside the repo" in err


def test_backslash_paths_are_normalized(repo, capsys):
    code, _, _ = _run(repo, capsys, "add-finding", "--rule", "CM-CONV", "--file", "pkg\\a.py",
                        "--line", "2", "--title", "bs", "--why", "w", "--fix", "f")
    assert code == 0
    [f] = RunStore(repo).resolve().read_agent_findings()
    assert f.location.file == "pkg/a.py"


def test_malformed_config_exits_2(repo, capsys):
    (repo / "codemate.toml").write_text("[agent\n", encoding="utf-8")
    code, _, err = _run(repo, capsys, "findings", "--pending")
    assert code == 2 and err.strip()


def test_absolute_path_through_another_spelling_is_accepted(repo, capsys):
    base = ["--rule", "CM-CONV", "--line", "2", "--title", "t", "--why", "w", "--fix", "f"]
    target = repo / "pkg" / "sub" / ".." / "a.py"
    code, *_ = _run(repo, capsys, "add-finding", "--file", str(target), *base)
    assert code == 0
    alias = repo.parent / "alias"
    try:
        alias.symlink_to(repo, target_is_directory=True)
    except (OSError, NotImplementedError):
        return
    code = main(["add-finding", "--repo", str(repo), "--file", str(alias / "pkg" / "b.py"), *base])
    assert code == 0
    files = {f.location.file for f in RunStore(repo).resolve().read_agent_findings()}
    assert files == {"pkg/a.py", "pkg/b.py"}


def test_non_ascii_title_survives_a_non_utf8_stdout(repo, monkeypatch):
    import io
    import sys

    RunStore(repo).resolve("latest").append_findings(
        [_finding("CM-LONG-00000009", "CM-LONG", Severity.LOW, "pkg/b.py", 7, Scope.UNCHANGED,
                  title="lines 11–11")]
    )
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="ascii", write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)
    assert main(["findings", "--repo", str(repo)]) == 0
    assert "lines 11–11".encode() in raw.getvalue()


def test_commands_from_a_subdirectory_use_the_repo_toplevel(repo, capsys, monkeypatch):
    monkeypatch.chdir(repo / "pkg")
    assert main(["findings"]) == 0
    assert "CM-CPLX-00000001" in capsys.readouterr().out


def test_commands_outside_a_git_repo_exit_2(tmp_path, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    cases = [
        (["findings", "--repo", str(plain)], "not a git repository"),
        (["render", "--repo", str(tmp_path / "missing")], "does not exist"),
    ]
    for argv, message in cases:
        assert main(argv) == 2
        assert message in capsys.readouterr().err


_SMELL = ["add-finding", "--rule", "CM-SMELL-AI", "--file", "pkg/a.py", "--why", "w", "--fix", "f"]


def test_repeated_add_finding_yields_one_finding_and_one_report_entry(repo, capsys):
    ids = [_run(repo, capsys, *_SMELL, "--line", "3", "--title", "God method")[1].strip() for _ in range(2)]
    assert ids[0] == ids[1]
    handle = RunStore(repo).resolve()
    assert [f.id for f in handle.read_agent_findings()] == [ids[0]]
    _, out, _ = _run(repo, capsys, "findings")
    assert out.count(ids[0]) == 1
    _run(repo, capsys, "render")
    assert (handle.dir / "report.md").read_text(encoding="utf-8").count(f"### {ids[0]} ") == 1


@pytest.mark.parametrize("lines", [["--line", "0"], ["--line", "-3"], ["--line", "2", "--end-line", "0"]])
def test_add_finding_rejects_lines_below_one(repo, capsys, lines):
    code, _, err = _run(repo, capsys, *_SMELL, *lines, "--title", "t")
    assert code == 2 and "--line" in err
    assert RunStore(repo).resolve().read_agent_findings() == []


def test_add_finding_title_is_kept_on_one_line(repo, capsys):
    code, out, _ = _run(repo, capsys, *_SMELL, "--line", "3", "--title", "God\n  method\tdoes\r\ntoo much ")
    [f] = RunStore(repo).resolve().read_agent_findings()
    assert code == 0 and f.title == "God method does too much" and f.id == out.strip()
    _, out, _ = _run(repo, capsys, "findings")
    [line] = [line for line in out.splitlines() if f.id in line]
    assert line.endswith("  God method does too much")


def test_annotate_rejects_line_zero(repo, capsys):
    code, _, err = _run(repo, capsys, "annotate", "CM-CPLX-00000001", "--verdict", "noise", "--why", "w",
                        "--location", "pkg/a.py:0")
    assert code == 2
    assert err.strip() == "invalid --location 'pkg/a.py:0': line must be 1 or greater"
    assert RunStore(repo).resolve().read_annotations() == {}


# -- status -------------------------------------------------------------------


def test_status_lines(repo, capsys):
    run = new_run_in(repo)
    run.write_heartbeat(time.time())
    run.update_phase(PhaseStatus(1, "", "stryker", "running", language="typescript",
                                 batches={"total": 4, "done": 1, "failed": 1}))
    run.update_phase(PhaseStatus(0, "apps/api", "lizard", "ran", language="typescript"))
    run.update_phase(PhaseStatus(4, "apps/api", "coverage", "running", language="typescript",
                                 batches={"total": 2, "done": 0, "failed": 0}))
    run.update_phase(PhaseStatus(5, None, "codemate", "skipped", "N+1 arrives in M6"))
    code, out, _ = _run(repo, capsys, "status")
    assert code == 0
    assert out.splitlines() == [
        f"run {run.dir.name}  running",
        "1  . (typescript)  stryker  running  batches 1/4, 1 failed",
        "0  apps/api (typescript)  lizard  ran",
        "4  apps/api (typescript)  coverage  running  batches 0/2",
        "5  -  codemate  skipped  N+1 arrives in M6",
    ]


def test_status_of_a_stopped_and_an_ended_run(repo, capsys):
    run = new_run_in(repo)
    run.write_heartbeat(time.time() - 100)
    assert _run(repo, capsys, "status")[1].splitlines()[0] == f"run {run.dir.name}  stopped"
    assert _run(repo, capsys, "status", "--run", "run1")[1].splitlines() == ["run run1  ended"]


def test_status_without_a_run_exits_2(tmp_path, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=plain, check=True)
    assert main(["status", "--repo", str(plain)]) == 2
    assert capsys.readouterr().err.strip() == "no run found: latest"


# -- findings --wait ------------------------------------------------------------


def _running_run(repo):
    run = new_run_in(repo)
    run.write_heartbeat(time.time())
    return run


def test_findings_wait_returns_when_a_finding_arrives(repo, capsys, monkeypatch):
    monkeypatch.setattr(cli, "WAIT_POLL_S", 0.05)
    run = _running_run(repo)

    def arrive():
        time.sleep(0.5)
        run.append_findings([_finding("CM-CPLX-00000042", "CM-CPLX", Severity.HIGH, "pkg/a.py", 20,
                                      Scope.CHANGED_LINES, "Complexity 15")])
        run.write_heartbeat(time.time())

    worker = threading.Thread(target=arrive)
    worker.start()
    try:
        t0 = time.monotonic()
        code, out, _ = _run(repo, capsys, "findings", "--pending", "--wait", "10")
        elapsed = time.monotonic() - t0
    finally:
        worker.join()
    lines = out.splitlines()
    assert code == 0 and elapsed < 5
    assert lines[0].startswith("CM-CPLX-00000042  high")
    assert lines[-2:] == ["# 1 pending", "# run still going"]


def test_findings_wait_returns_at_once_when_ended(repo, capsys):
    run = _running_run(repo)
    info = run.read_info()
    info.state = "ended"
    run.write_info(info)
    t0 = time.monotonic()
    code, out, _ = _run(repo, capsys, "findings", "--pending", "--wait", "10")
    assert code == 0 and time.monotonic() - t0 < 1
    assert out.splitlines() == ["# 0 pending"]


def test_findings_wait_returns_at_once_when_stopped(repo, capsys):
    run = _running_run(repo)
    run.write_heartbeat(time.time() - 100)
    t0 = time.monotonic()
    code, out, _ = _run(repo, capsys, "findings", "--pending", "--wait", "10")
    assert code == 0 and time.monotonic() - t0 < 1
    assert out.splitlines() == ["# 0 pending", "# run stopped before it ended; see codemate status"]


def test_findings_wait_gives_up_at_the_deadline(repo, capsys, monkeypatch):
    monkeypatch.setattr(cli, "WAIT_POLL_S", 0.05)
    _running_run(repo)
    t0 = time.monotonic()
    code, out, _ = _run(repo, capsys, "findings", "--pending", "--wait", "0.3")
    elapsed = time.monotonic() - t0
    assert code == 0 and 0.3 <= elapsed < 5
    assert out.splitlines() == ["# 0 pending", "# run still going"]


def test_findings_wait_returns_at_once_when_the_budget_is_used_up(repo, capsys, monkeypatch):
    monkeypatch.setattr(cli, "WAIT_POLL_S", 30.0)
    run = _running_run(repo)
    run.append_findings([_finding("CM-CPLX-00000042", "CM-CPLX", Severity.HIGH, "pkg/a.py", 20, Scope.CHANGED_LINES)])
    _config(repo, 1)
    assert _run(repo, capsys, "annotate", "CM-CPLX-00000042", "--verdict", "noise", "--why", "w")[0] == 0
    t0 = time.monotonic()
    code, out, _ = _run(repo, capsys, "findings", "--pending", "--wait", "10")
    assert code == 0 and time.monotonic() - t0 < 5
    assert out.splitlines() == ["# annotation budget used up (1)", "# run still going"]


def test_pending_without_wait_names_a_running_run(repo, capsys):
    _running_run(repo)
    _, out, _ = _run(repo, capsys, "findings", "--pending")
    assert out.splitlines() == ["# 0 pending", "# run still going"]
    _, out, _ = _run(repo, capsys, "findings")
    assert out == ""


def test_findings_wait_needs_pending(repo, capsys):
    code, _, err = _run(repo, capsys, "findings", "--wait", "5")
    assert code == 2 and err.strip() == "--wait needs --pending"


def test_wait_seconds_is_capped():
    assert _wait_seconds(900) == 540
    assert _wait_seconds(-1) == 0
    assert _wait_seconds("2.5") == 2.5


@pytest.mark.parametrize("text", ["x", "nan"])
def test_wait_seconds_rejects_a_non_number(repo, text):
    with pytest.raises(SystemExit) as exc:
        main(["findings", "--repo", str(repo), "--pending", "--wait", text])
    assert exc.value.code == 2


def test_show_prints_mutant_diffs(repo, capsys):
    handle = RunStore(repo).resolve("latest")
    mutant = {
        "id": 8, "mutator": "LogicalOperator", "line": 14, "column": 7, "end_line": 14,
        "original": 'kind === "wholesale" && total > 1000',
        "replacement": 'kind === "wholesale" || total > 1000',
        "status": "Survived", "covered_by": ["billing > classifies retail and wholesale"],
        "static": False,
    }
    handle.append_findings([Finding(
        "CM-MUT-00000009", 1, "CM-MUT", Severity.MEDIUM, "python", Location("pkg/a.py", 14, 14),
        Scope.CHANGED_LINES, "Surviving mutant", "m", Evidence("stryker", None, {"mutants": [mutant]}),
    )])
    _, out, _ = _run(repo, capsys, "show", "CM-MUT-00000009")
    assert "mutants:\n  #8 LogicalOperator at 14:7, covered by 1 test\n" in out
    assert '      - kind === "wholesale" && total > 1000\n' in out
    assert '      + kind === "wholesale" || total > 1000\n' in out
    assert "      tests: billing > classifies retail and wholesale\n" in out
    assert out.index("mutants:") < out.index("evidence:")
