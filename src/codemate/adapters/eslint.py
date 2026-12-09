"""ESLint: the TypeScript / JavaScript linter, run through the project's own install."""
from __future__ import annotations

import json
from pathlib import Path

from codemate.adapters.lint import LintIssue, issue_file
from codemate.config import TestOverride
from codemate.model import Location, Severity
from codemate.scope.roots import ProjectRoot

_CONFIG_FILES = (
    *(f"eslint.config.{ext}" for ext in ("js", "mjs", "cjs", "ts", "mts", "cts")),
    ".eslintrc",
    *(f".eslintrc.{ext}" for ext in ("js", "cjs", "json", "yml", "yaml")),
)
# What npm prints when `npx --no` refuses to download the missing tool.
_NOT_INSTALLED = ("could not determine executable to run", "npx canceled due to missing packages")


def has_eslint_config(root_dir: Path) -> bool:
    if any((root_dir / name).is_file() for name in _CONFIG_FILES):
        return True
    try:
        data = json.loads((root_dir / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and "eslintConfig" in data


def _is_ignored_notice(message: dict) -> bool:
    """ESLint's "File ignored ..." warnings for explicitly passed files: not a lint issue."""
    return (
        message.get("ruleId") is None
        and message.get("severity") == 1
        and str(message.get("message", "")).startswith("File ignored")
    )


def parse_eslint(items: list[dict], repo: Path, cwd: Path | None = None) -> list[LintIssue]:
    """Issues from ``eslint --format json``; relative paths resolve against ``cwd`` (default ``repo``)."""
    base = repo if cwd is None else cwd
    issues: list[LintIssue] = []
    for item in items:
        file = issue_file(str(item["filePath"]), repo, base)
        if file is None:
            continue
        for m in item.get("messages", []):
            if _is_ignored_notice(m):
                continue
            line = int(m.get("line") or 1)
            end = int(m.get("endLine") or line)
            severity = Severity.MEDIUM if m.get("severity") == 2 else Severity.LOW
            issues.append(
                LintIssue(
                    Location(file, line, max(end, line)),
                    m.get("ruleId") or "unknown",
                    str(m.get("message", "")),
                    severity,
                    "eslint",
                    int(m.get("column") or 0),
                )
            )
    return issues


class EslintLinter:
    tool = "eslint"
    config_label = "ESLint"
    ok_exit_codes = (0, 1)  # 1 means "found problems", a normal run

    def has_config(self, root_dir: Path) -> bool:
        return has_eslint_config(root_dir)

    def commands(
        self, repo: Path, root: ProjectRoot, files: list[str], ov: TestOverride | None
    ) -> list[list[str]]:
        # "--" keeps npm from reading "--format" as its own flag (--format-package-lock).
        return [["npx", "--no", "--", "eslint", "--format", "json", *files]]

    def is_missing(self, returncode: int, stdout: str, stderr: str) -> bool:
        return returncode == 127 or any(text in stderr or text in stdout for text in _NOT_INSTALLED)

    def parse(self, items: list[dict], repo: Path, cwd: Path) -> list[LintIssue]:
        return parse_eslint(items, repo, cwd)
