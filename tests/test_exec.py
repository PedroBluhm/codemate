import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from codemate.exec import CompletedCommand, SubprocessExecutor, _popen_kwargs
from tests.helpers import FakeExecutor


def test_runs_command_and_captures_output(tmp_path):
    r = SubprocessExecutor().run([sys.executable, "-c", "print('hi')"], tmp_path)
    assert r.returncode == 0 and r.stdout.strip() == "hi" and r.duration_s >= 0


def test_missing_executable_returns_127(tmp_path):
    r = SubprocessExecutor().run(["definitely-not-a-tool-xyz"], tmp_path)
    assert r.returncode == 127 and r.stderr


def test_timeout_returns_124(tmp_path):
    r = SubprocessExecutor().run(
        [sys.executable, "-c", "import time; time.sleep(5)"], tmp_path, timeout=0.5
    )
    assert r.returncode == 124


def test_env_is_merged_over_environ(tmp_path):
    code = "import os; print(os.environ['CM_X'], 'PATH' in os.environ)"
    r = SubprocessExecutor().run([sys.executable, "-c", code], tmp_path, env={"CM_X": "1"})
    assert r.stdout.split() == ["1", "True"]


def test_non_utf8_output_is_replaced(tmp_path):
    code = "import sys; sys.stdout.buffer.write(bytes([97,255,98]))"
    r = SubprocessExecutor().run([sys.executable, "-c", code], tmp_path)
    assert r.returncode == 0 and r.stdout == "a�b"


def test_safe_from_many_threads(tmp_path):
    ex = SubprocessExecutor()
    with ThreadPoolExecutor(8) as pool:
        results = list(
            pool.map(lambda i: ex.run([sys.executable, "-c", f"print({i})"], tmp_path), range(16))
        )
    assert [r.stdout.strip() for r in results] == [str(i) for i in range(16)]


def test_fake_executor_rules_and_default_127(tmp_path):
    fake = FakeExecutor([(lambda c: c[0] == "a", lambda c, cwd: CompletedCommand(0, "ok", "", 0.0))])
    assert fake.run(["a", "x"], tmp_path).stdout == "ok"
    assert fake.run(["b"], tmp_path).returncode == 127
    assert fake.calls == [["a", "x"], ["b"]]


def test_fake_executor_counts_peak_concurrency(tmp_path):
    def slow(cmd, cwd):
        time.sleep(0.2)
        return CompletedCommand(0, "", "", 0.2)

    fake = FakeExecutor([(lambda c: True, slow)])
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: fake.run(["t", str(i)], tmp_path), range(4)))
    assert fake.max_concurrency == 4 and len(fake.calls) == 4


def test_timeout_kills_grandchildren_and_returns_promptly(tmp_path):
    code = (
        "import subprocess, sys, time\n"
        "print('partial', flush=True)\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'])\n"
        "time.sleep(8)\n"
    )
    t0 = time.monotonic()
    r = SubprocessExecutor().run([sys.executable, "-c", code], tmp_path, timeout=1)
    assert r.returncode == 124
    assert time.monotonic() - t0 < 5
    assert "partial" in r.stdout


def test_bare_name_is_not_treated_as_cwd_path(tmp_path, monkeypatch):
    (tmp_path / "python-decoy").mkdir()
    monkeypatch.chdir(tmp_path)
    r = SubprocessExecutor().run(["python-decoy"], tmp_path)
    assert r.returncode == 127 and "not found" in r.stderr


def test_relative_path_resolves_against_run_cwd_not_process_cwd(tmp_path):
    # exists relative to the process cwd (repo root), but not relative to ``cwd``
    r = SubprocessExecutor().run(["src/codemate/exec.py"], tmp_path)
    assert r.returncode == 127 and "not found" in r.stderr


@pytest.mark.skipif(os.name != "nt", reason="console windows exist only on Windows")
def test_tool_processes_get_no_window_on_windows():
    flags = _popen_kwargs()["creationflags"]
    assert flags & subprocess.CREATE_NO_WINDOW
    assert flags & subprocess.CREATE_NEW_PROCESS_GROUP


@pytest.mark.skipif(os.name == "nt", reason="POSIX sessions")
def test_tool_processes_get_their_own_session_on_posix():
    assert _popen_kwargs() == {"start_new_session": True}
