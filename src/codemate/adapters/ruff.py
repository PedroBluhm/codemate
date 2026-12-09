"""ruff: the Python linter, run through the root's interpreter, else the ``ruff`` on PATH."""
from __future__ import annotations

import tomllib
from collections.abc import Callable
from pathlib import Path

from codemate.adapters.lint import LintIssue, issue_file
from codemate.config import TestOverride
from codemate.model import Location, Severity
from codemate.scope.roots import ProjectRoot

_CONFIG_FILES = ("ruff.toml", ".ruff.toml")
_CHECK = ["check", "--output-format", "json", "--exit-zero"]


def has_ruff_config(root_dir: Path) -> bool:
    if any((root_dir / name).is_file() for name in _CONFIG_FILES):
        return True
    try:
        data = tomllib.loads((root_dir / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return "ruff" in data.get("tool", {})


def parse_ruff(items: list[dict], repo: Path, cwd: Path | None = None) -> list[LintIssue]:
    """Issues from ``ruff check --output-format json``; relative paths resolve against ``cwd``."""
    base = repo if cwd is None else cwd
    issues: list[LintIssue] = []
    for item in items:
        file = issue_file(str(item["filename"]), repo, base)
        if file is None:
            continue
        start = item["location"]
        line = int(start["row"])
        end = int((item.get("end_location") or start)["row"])
        issues.append(
            LintIssue(
                Location(file, line, max(end, line)),
                item.get("code") or "syntax-error",
                str(item.get("message", "")),
                Severity.MEDIUM,
                "ruff",
                int(start.get("column") or 0),
            )
        )
    return issues


class RuffLinter:
    tool = "ruff"
    config_label = "ruff"
    ok_exit_codes = (0,)  # --exit-zero: findings never change the exit code

    def __init__(self, python_for: Callable[[Path, ProjectRoot, TestOverride | None], str]) -> None:
        self._python_for = python_for

    def has_config(self, root_dir: Path) -> bool:
        return has_ruff_config(root_dir)

    def commands(
        self, repo: Path, root: ProjectRoot, files: list[str], ov: TestOverride | None
    ) -> list[list[str]]:
        python = self._python_for(repo, root, ov)
        return [[python, "-m", "ruff", *_CHECK, *files], ["ruff", *_CHECK, *files]]

    def is_missing(self, returncode: int, stdout: str, stderr: str) -> bool:
        return returncode == 127 or "No module named ruff" in stderr

    def parse(self, items: list[dict], repo: Path, cwd: Path) -> list[LintIssue]:
        return parse_ruff(items, repo, cwd)
