"""The engine as a background process: its heartbeat, the run state readers see, and how it starts.

``codemate review --detach`` prepares a run, starts ``codemate _engine`` with :func:`spawn_engine`
and returns. The engine beats a heartbeat while its phases run; a reader that sees the heartbeat go
stale on a run that never ended knows the engine died.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import TracebackType
from typing import Literal, Self

from codemate.store import RunHandle

HEARTBEAT_S = 5.0
STALE_S = 30.0

RunState = Literal["running", "ended", "stopped"]


class Heartbeat:
    """Write the run's heartbeat on enter, then every ``HEARTBEAT_S`` from a daemon thread, until exit."""

    def __init__(self, run: RunHandle) -> None:
        self.run = run
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> Self:
        self.run.write_heartbeat(time.time())
        self._thread = threading.Thread(target=self._beat, name="codemate-heartbeat", daemon=True)
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()

    def _beat(self) -> None:
        while not self._stop.wait(HEARTBEAT_S):
            try:
                self.run.write_heartbeat(time.time())
            except OSError:
                pass  # one missed beat is harmless: readers allow STALE_S, and the next tick retries


def run_state(run: RunHandle, now: float) -> RunState:
    """``ended`` once run.json says so; ``running`` while the heartbeat is fresh; else ``stopped``."""
    if run.read_info().state == "ended":
        return "ended"
    beat = run.read_heartbeat()
    if beat is not None and now - beat <= STALE_S:
        return "running"
    return "stopped"


def spawn_engine(repo: Path, run: RunHandle) -> None:
    """Start ``codemate _engine`` for ``run`` in the background; its output goes to ``<run>/engine.log``."""
    # -P: the cwd is the reviewed repo, and a top-level ``token.py`` there must not shadow the stdlib.
    argv = [sys.executable, "-P", "-m", "codemate", "_engine", "--repo", str(repo), "--run", run.dir.name]
    with open(run.dir / "engine.log", "ab") as log:
        kw: dict = {"cwd": repo, "stdin": subprocess.DEVNULL, "stdout": log, "stderr": log, "close_fds": True}
        if os.name != "nt":
            subprocess.Popen(argv, start_new_session=True, **kw)
            return
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:
            # Out of the caller's job, so the engine outlives a terminal or agent that kills its job.
            subprocess.Popen(argv, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kw)
        except OSError:
            subprocess.Popen(argv, creationflags=flags, **kw)  # a job that forbids breakaway
