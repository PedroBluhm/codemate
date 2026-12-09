"""What a language's own linter has to provide, and the issue shape every linter parses into."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from codemate.config import TestOverride
from codemate.coverage.lcov import repo_relative
from codemate.model import Location, Severity
from codemate.scope.roots import ProjectRoot


@dataclass(frozen=True)
class LintIssue:
    location: Location
    rule: str
    message: str
    severity: Severity
    tool: str
    column: int = 0


class Linter(Protocol):
    """A project's own linter: Codemate ships no rules, so it only finds, runs and reads the tool."""

    tool: str
    config_label: str
    ok_exit_codes: tuple[int, ...]

    def has_config(self, root_dir: Path) -> bool: ...

    def commands(
        self, repo: Path, root: ProjectRoot, files: list[str], ov: TestOverride | None
    ) -> list[list[str]]:
        """Candidate commands in preference order; the first whose tool is present is used."""
        ...

    def is_missing(self, returncode: int, stdout: str, stderr: str) -> bool: ...

    def parse(self, items: list[dict], repo: Path, cwd: Path) -> list[LintIssue]: ...


def issue_file(path: str, repo: Path, cwd: Path) -> str | None:
    """Repo-relative POSIX path of a linter-reported file, or None outside the repo."""
    # Windows tools write "\"; it must not survive into a repo-relative path.
    return repo_relative(path.replace("\\", "/"), repo, cwd)
