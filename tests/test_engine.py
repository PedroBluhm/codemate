"""Background runs: the heartbeat, the run state, prepare/load, and the detached engine."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from codemate import engine
from codemate.cli import build_parser, main
from codemate.engine import Heartbeat, run_state
from codemate.review import ReviewOptions, load_prepared, prepare_review
from tests.helpers import make_fixture_repo, new_run_in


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
    done = subprocess.run([sys.executable, "-m", "codemate", "review", "--detach", "--phases", "0", "--repo", str(repo)],
                          check=False, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    run_dir = Path(done.stdout.strip().splitlines()[-1])
    deadline = time.monotonic() + 120
    while json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["state"] != "ended":
        assert time.monotonic() < deadline, (run_dir / "engine.log").read_text(encoding="utf-8")
        time.sleep(0.5)
    assert (run_dir / "report.md").is_file()
