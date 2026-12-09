"""Run external tools: a small protocol, a real implementation, and its result type."""
from __future__ import annotations

import os
import shutil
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
        exe = argv[0] if Path(argv[0]).exists() else shutil.which(argv[0])
        if exe is None:
            return CompletedCommand(127, "", f"executable not found: {argv[0]}", 0.0)
        argv[0] = exe
        full_env = {**os.environ, **env} if env else None
        try:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                check=False,
                env=full_env,
                capture_output=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as e:
            return CompletedCommand(
                124, _text(e.stdout), _text(e.stderr), time.monotonic() - start
            )
        except OSError as e:
            return CompletedCommand(127, "", f"cannot run {argv[0]}: {e}", time.monotonic() - start)
        return CompletedCommand(
            proc.returncode, _text(proc.stdout), _text(proc.stderr), time.monotonic() - start
        )
