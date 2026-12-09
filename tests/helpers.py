"""Shared test helpers."""
from __future__ import annotations

import subprocess
from pathlib import Path


def lines(n: int) -> str:
    return "".join(f"line{i}\n" for i in range(1, n + 1))


def edit(text: str, line: int) -> str:
    parts = text.splitlines(keepends=True)
    parts[line - 1] = f"edited{line}\n"
    return "".join(parts)


def drop(text: str, start: int, end: int) -> str:
    parts = text.splitlines(keepends=True)
    return "".join(parts[: start - 1] + parts[end:])


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8"
    )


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
    _git(repo, "init", "-b", branch)
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "commit.gpgsign", "false")
    _apply(repo, base)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature")
    if head:
        _apply(repo, head)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "head")
    if dirty:
        _apply(repo, dirty)
    if untracked:
        _apply(repo, untracked)
    return repo
