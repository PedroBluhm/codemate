"""Run external tools: a small protocol, a real implementation, and its result type."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass
class CompletedCommand:
    returncode: int
    stdout: str
    stderr: str
    duration_s: float


class CommandExecutor(Protocol):
    def run(
        self,
        cmd: Sequence[str],
        cwd: Path,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> CompletedCommand: ...


def _text(data: str | bytes | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


class SubprocessExecutor:
    """Stateless, so ``run`` is safe to call concurrently from many threads."""

    def run(
        self,
        cmd: Sequence[str],
        cwd: Path,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> CompletedCommand:
        start = time.monotonic()
        argv = list(cmd)
        if not argv:
            return CompletedCommand(127, "", "empty command", 0.0)
        exe = _resolve(argv[0], Path(cwd))
        if exe is None:
            return CompletedCommand(127, "", f"executable not found: {argv[0]}", 0.0)
        argv[0] = exe
        full_env = {**os.environ, **env} if env else None
        try:
            proc = subprocess.Popen(
                argv,
                cwd=cwd,
                env=full_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                **_popen_kwargs(),
            )
        except OSError as e:
            return CompletedCommand(127, "", f"cannot run {argv[0]}: {e}", time.monotonic() - start)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=_DRAIN_S)
            except subprocess.TimeoutExpired as e:
                out, err = e.stdout, e.stderr
            return CompletedCommand(124, _text(out), _text(err), time.monotonic() - start)
        return CompletedCommand(proc.returncode, _text(out), _text(err), time.monotonic() - start)


_DRAIN_S = 2.0


def _popen_kwargs() -> dict:
    """A tool gets its own process group, so a timeout kills its whole tree.

    On Windows it also gets no console window: the detached engine has no console, so each ``node``
    or ``npx`` it starts would otherwise open one.
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _resolve(name: str, cwd: Path) -> str | None:
    """Paths (absolute, or containing a separator) resolve against ``cwd``; bare names use PATH."""
    if os.path.isabs(name) or "/" in name or os.sep in name:
        path = Path(name) if os.path.isabs(name) else cwd / name
        return str(path) if path.exists() else None
    return shutil.which(name)


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                timeout=10,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass
