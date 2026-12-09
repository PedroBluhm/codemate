"""Background runs: the heartbeat, the run state, prepare/load, and the detached engine."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from codemate import engine
from codemate import review as review_module
from codemate.cli import build_parser, main
from codemate.engine import Heartbeat, run_state, spawn_engine
from codemate.review import (
    ReviewOptions,
    abandon_run,
    load_prepared,
    prepare_review,
    review,
)
from codemate.store import RunHandle, RunStore
from tests.helpers import FakeExecutor, make_fixture_repo, new_run_in

# A reviewed repo's top-level modules that would shadow the stdlib if the engine had the repo on sys.path.
_SHADOWS = {name: f"raise SystemExit('the engine imported the repo {name}')\n" for name in ("token.py", "queue.py")}


def _end(run):
    info = run.read_info()
    info.state = "ended"
    run.write_info(info)


def test_run_state(tmp_path):
    run = new_run_in(tmp_path)
    assert run_state(run, 120.0) == "stopped"  # no heartbeat yet
    run.write_heartbeat(100.0)
    assert run_state(run, 120.0) == "running"
    assert run_state(run, 130.0) == "running"
    assert run_state(run, 131.0) == "stopped"
    _end(run)
    assert run_state(run, 120.0) == "ended"
    assert run_state(run, 10_000.0) == "ended"


def test_heartbeat_ticks_and_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "HEARTBEAT_S", 0.05)
    run = new_run_in(tmp_path)
    with Heartbeat(run):
        first = run.read_heartbeat()
        assert first is not None
        deadline = time.monotonic() + 5
        while run.read_heartbeat() == first:
            assert time.monotonic() < deadline, "the heartbeat never advanced"
            time.sleep(0.02)
    last = run.read_heartbeat()
    time.sleep(0.2)
    assert run.read_heartbeat() == last


def test_heartbeat_stops_when_the_body_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "HEARTBEAT_S", 0.05)
    run = new_run_in(tmp_path)
    beat = Heartbeat(run)
    with pytest.raises(RuntimeError), beat:
        raise RuntimeError("task crashed")
    last = run.read_heartbeat()
    time.sleep(0.2)
    assert run.read_heartbeat() == last


def test_prepare_then_load_prepared_round_trips(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    opts = ReviewOptions(base="main", phases={0, 3}, jobs=2)
    prepared = prepare_review(repo, opts)
    run = prepared.run
    assert run.read_json("options.json") == {"base": "main", "all_files": False, "phases": [0, 3], "jobs": 2}
    assert run_state(run, time.time()) == "running"  # the first heartbeat is prepare's
    assert {p.status for p in run.read_info().phases if p.phase == 0} == {"pending"}
    loaded = load_prepared(repo, run.dir.name)
    assert loaded.opts == opts
    assert loaded.found.roots == prepared.found.roots and loaded.found.roots
    assert loaded.changes == prepared.changes and loaded.jobs == 2
    assert loaded.run.dir == run.dir and loaded.config.phases_enabled == {0, 3}


def test_options_without_phases_round_trip_as_none(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    prepared = prepare_review(repo, ReviewOptions(base="main"))
    assert prepared.run.read_json("options.json")["phases"] is None
    assert load_prepared(repo, prepared.run.dir.name).opts == ReviewOptions(base="main")


def test_engine_command_runs_a_prepared_run_to_the_end(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    run = prepare_review(repo, ReviewOptions(phases={0})).run  # lizard only: runs in-process
    assert main(["_engine", "--repo", str(repo), "--run", run.dir.name]) == 0
    assert run.read_info().state == "ended"
    assert any(f.rule == "CM-CPLX" for f in run.read_findings())
    assert (run.dir / "report.md").is_file()


def test_the_engine_beats_before_it_loads_the_run(tmp_path, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)
    run = prepare_review(repo, ReviewOptions(phases={0})).run
    run.write_heartbeat(0.0)  # prepare's heartbeat gone stale: a slow engine start would read stopped
    real, seen = review_module.load_prepared, []

    def load(repo, run_id):
        seen.append(run_state(run, time.time()))
        return real(repo, run_id)

    monkeypatch.setattr("codemate.cli.load_prepared", load)
    assert main(["_engine", "--repo", str(repo), "--run", run.dir.name]) == 0
    assert seen == ["running"]


def test_engine_command_with_an_unknown_run_exits_2(tmp_path, capsys):
    repo = make_fixture_repo("py-pytest", tmp_path)
    assert main(["_engine", "--repo", str(repo), "--run", "nope"]) == 2
    assert capsys.readouterr().err.strip() == "no run found: nope"


def test_engine_command_is_hidden_from_usage():
    parser = build_parser()
    assert "_engine" not in parser.format_usage() and "_engine" not in parser.format_help()
    assert "status" in parser.format_usage()


@pytest.mark.slow
def test_a_detached_review_finishes_after_the_command_returns(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    for name, text in _SHADOWS.items():
        (repo / name).write_text(text, encoding="utf-8")
    done = subprocess.run([sys.executable, "-m", "codemate", "review", "--detach", "--phases", "0", "--repo", str(repo)],
                          check=False, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    run_dir = Path(done.stdout.strip().splitlines()[-1])
    run = RunHandle(run_dir)  # its reads retry while Windows refuses run.json during the engine's replace
    deadline = time.monotonic() + 120
    while run.read_info().state != "ended":
        assert time.monotonic() < deadline, (run_dir / "engine.log").read_text(encoding="utf-8")
        time.sleep(0.5)
    assert (run_dir / "report.md").is_file()
    assert (run_dir / "engine.log").read_text(encoding="utf-8") == ""  # the repo's token.py was never imported


# -- starting the engine ---------------------------------------------------------


class _Started:
    """Stands in for the engine's Popen: records the call, starts nothing."""

    def __init__(self, calls, refuse_breakaway=False):
        self.calls = calls
        self.refuse_breakaway = refuse_breakaway

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        if self.refuse_breakaway and kw.get("creationflags", 0) & breakaway:
            raise PermissionError(5, "Access is denied")
        return object()


def test_spawn_engine_argv_and_process_options(tmp_path, monkeypatch):
    run = new_run_in(tmp_path)
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _Started(calls))
    spawn_engine(tmp_path, run)
    [(argv, kw)] = calls
    assert argv == [sys.executable, "-P", "-m", "codemate", "_engine", "--repo", str(tmp_path), "--run", run.dir.name]
    assert kw["cwd"] == tmp_path and kw["stdin"] == subprocess.DEVNULL and kw["close_fds"] is True
    assert kw["stdout"] is kw["stderr"] and Path(kw["stdout"].name) == run.dir / "engine.log"
    assert kw["stdout"].closed  # the parent's handle is closed once the engine has it
    if os.name == "nt":
        want = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB
        assert kw["creationflags"] == want
    else:
        assert kw["start_new_session"] is True


@pytest.mark.skipif(os.name != "nt", reason="jobs exist only on Windows")
def test_spawn_engine_retries_without_breakaway_when_the_job_forbids_it(tmp_path, monkeypatch):
    run = new_run_in(tmp_path)
    calls = []
    monkeypatch.setattr(subprocess, "Popen", _Started(calls, refuse_breakaway=True))
    spawn_engine(tmp_path, run)
    assert [kw["creationflags"] for _, kw in calls] == [
        subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB,
        subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
    ]


def _assert_abandoned(run, reason):
    info = run.read_info()
    assert info.state == "ended"
    assert not [p for p in info.phases if p.status in ("pending", "running")]
    failed = [p for p in info.phases if p.status == "failed"]
    assert failed and all(p.reason == reason for p in failed)
    assert (run.dir / "report.md").is_file()


def test_a_detached_review_whose_engine_cannot_start_ends_at_once(tmp_path, monkeypatch, capsys):
    repo = make_fixture_repo("py-pytest", tmp_path)
    real = subprocess.Popen
    tries = []

    def popen(args, *a, **kw):  # git and the other subprocess.run calls still really run
        if "_engine" in args:
            tries.append(kw)
            raise OSError("no engine\nfor you")
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", popen)
    assert main(["review", "--detach", "--phases", "0,3", "--repo", str(repo)]) == 1
    out, err = capsys.readouterr()
    reason = "the engine did not start: OSError: no engine for you"
    assert err.splitlines() == [reason] and out == ""
    assert len(tries) == (2 if os.name == "nt" else 1)  # with, then without, breakaway on Windows
    run = RunStore(repo).resolve()
    _assert_abandoned(run, reason)
    assert run_state(run, time.time()) == "ended"


def test_an_engine_that_cannot_load_its_run_ends_it(tmp_path, monkeypatch, capsys):
    repo = make_fixture_repo("py-pytest", tmp_path)
    run = prepare_review(repo, ReviewOptions(phases={0, 3})).run

    def broken(repo, run_id):
        raise ValueError("options.json\nis damaged")

    monkeypatch.setattr("codemate.cli.load_prepared", broken)
    assert main(["_engine", "--repo", str(repo), "--run", run.dir.name]) == 1
    reason = "the engine could not load the run: ValueError: options.json is damaged"
    assert capsys.readouterr().err.splitlines() == [reason]
    _assert_abandoned(run, reason)


def test_an_engine_that_cannot_even_read_its_run_exits_1(tmp_path, monkeypatch, capsys):
    repo = make_fixture_repo("py-pytest", tmp_path)
    run = prepare_review(repo, ReviewOptions(phases={0})).run

    def broken(repo, run_id):
        raise ValueError("damaged")

    monkeypatch.setattr("codemate.cli.load_prepared", broken)
    (run.dir / "run.json").write_text("{not json", encoding="utf-8")
    assert main(["_engine", "--repo", str(repo), "--run", run.dir.name]) == 1
    err = capsys.readouterr().err.splitlines()
    assert err[0] == "the engine could not load the run: ValueError: damaged"
    assert err[1].startswith("could not end the run and render its report: JSONDecodeError")
    assert (run.dir / "run.json").read_text(encoding="utf-8") == "{not json"


# -- the end of a run: statuses, then the report, then "ended" ------------------------


def _review_ends(repo):
    review(repo, ReviewOptions(phases={0}), executor=FakeExecutor())


def _abandon_ends(repo):
    abandon_run(prepare_review(repo, ReviewOptions(phases={0})).run, "the engine did not start: OSError: x")


_ENDINGS = pytest.mark.parametrize("finish", [_review_ends, _abandon_ends], ids=["execute_review", "abandon_run"])


@_ENDINGS
def test_a_run_reads_running_until_its_report_is_rendered(tmp_path, monkeypatch, finish):
    repo = make_fixture_repo("py-pytest", tmp_path)
    seen = []

    def render(handle):
        info = handle.read_info()
        seen.append((info.state, sorted({p.status for p in info.phases})))
        return real_render(handle)

    real_render = review_module.render_reports
    monkeypatch.setattr(review_module, "render_reports", render)
    finish(repo)
    run = RunStore(repo).resolve()
    [(state, statuses)] = seen
    assert state == "running"  # a reader that sees "ended" always finds the report
    assert not {"pending", "running"} & set(statuses)  # the report shows only final statuses
    assert run.read_info().state == "ended" and (run.dir / "report.md").is_file()


@_ENDINGS
def test_a_render_failure_still_ends_the_run(tmp_path, monkeypatch, finish):
    repo = make_fixture_repo("py-pytest", tmp_path)

    def broken(handle):
        raise RuntimeError("render broke")

    monkeypatch.setattr(review_module, "render_reports", broken)
    with pytest.raises(RuntimeError, match="render broke"):
        finish(repo)
    info = RunStore(repo).resolve().read_info()
    assert info.state == "ended"
    assert not [p for p in info.phases if p.status in ("pending", "running")]
