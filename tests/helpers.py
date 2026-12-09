"""Shared test helpers."""
from __future__ import annotations

import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from codemate.model import RunInfo
from codemate.store import RunHandle, RunStore


def lines(n: int) -> str:
    return "".join(f"line{i}\n" for i in range(1, n + 1))


def edit(text: str, line: int) -> str:
    parts = text.splitlines(keepends=True)
    parts[line - 1] = f"edited{line}\n"
    return "".join(parts)


def drop(text: str, start: int, end: int) -> str:
    parts = text.splitlines(keepends=True)
    return "".join(parts[: start - 1] + parts[end:])


def git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` and return its stdout; a non-zero exit raises."""
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def _apply(repo: Path, files: dict[str, str | None]) -> None:
    for name, content in files.items():
        path = repo / name
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="")


def make_repo(
    tmp_path: Path,
    base: dict[str, str],
    head: dict[str, str | None] | None = None,
    dirty: dict[str, str | None] | None = None,
    untracked: dict[str, str] | None = None,
    branch: str = "main",
) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", branch)
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "config", "commit.gpgsign", "false")
    _apply(repo, base)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")
    git(repo, "checkout", "-b", "feature")
    if head:
        _apply(repo, head)
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "head")
    if dirty:
        _apply(repo, dirty)
    if untracked:
        _apply(repo, untracked)
    return repo


FIXTURES = Path(__file__).parent / "fixtures"


def _read_tree(root: Path) -> dict[str, str | None]:
    files: dict[str, str | None] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            files[path.relative_to(root).as_posix()] = path.read_bytes().decode("utf-8")
    return files


def make_fixture_repo(name: str, tmp_path: Path) -> Path:
    """A repo on ``feature`` built from ``tests/fixtures/<name>``: ``base/`` on main, ``head/`` on top."""
    return make_repo(
        tmp_path, _read_tree(FIXTURES / name / "base"), _read_tree(FIXTURES / name / "head")
    )


def npm_ci_or_skip(repo: Path) -> None:
    """Install ``repo``'s locked npm dependencies; skip the test when npm is missing or ``npm ci`` fails."""
    if shutil.which("npx") is None or shutil.which("npm") is None:
        pytest.skip("npm/npx not installed")
    out = subprocess.run(
        ["npm", "ci"], cwd=repo, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
        shell=sys.platform == "win32",
    )
    if out.returncode != 0:
        tail = [line for line in (out.stderr or out.stdout).splitlines() if line.strip()]
        pytest.skip(f"npm ci failed: {tail[-1] if tail else f'exit code {out.returncode}'}")


def new_run_in(repo: Path) -> RunHandle:
    """A fresh run under ``repo/.codemate/runs/`` with an empty phase list."""
    store = RunStore(repo)
    run_id = store.new_run_id(datetime.now(UTC))
    return store.create_run(RunInfo(run_id, "running", "changed", "main", "", "", False, [], []))


class FakeExecutor:
    """Test double for ``CommandExecutor``: first matching rule answers, else 127.

    Thread-safe: records ``calls`` and the peak of simultaneous ``run`` calls in
    ``max_concurrency``. It never serializes handlers, so a sleeping handler lets
    tests observe concurrency.
    """

    def __init__(self, rules=None) -> None:
        import threading

        self.rules = list(rules or [])
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str] | None] = []
        self.max_concurrency = 0
        self._active = 0
        self._lock = threading.Lock()

    def run(self, cmd, cwd, env=None, timeout=None):
        from codemate.exec import CompletedCommand

        cmd = list(cmd)
        with self._lock:
            self.calls.append(cmd)
            self.envs.append(dict(env) if env else None)
            self._active += 1
            self.max_concurrency = max(self.max_concurrency, self._active)
        try:
            for matches, handler in self.rules:
                if matches(cmd):
                    return handler(cmd, Path(cwd))
            return CompletedCommand(127, "", f"no fake rule for {cmd[0] if cmd else ''}", 0.0)
        finally:
            with self._lock:
                self._active -= 1
