"""Phase 4 lint findings from the project's own linter and config."""
from __future__ import annotations

import json
import time
from pathlib import Path, PurePosixPath

from codemate.adapters import ADAPTERS
from codemate.adapters.eslint import has_eslint_config, parse_eslint
from codemate.adapters.lint import Linter, LintIssue
from codemate.adapters.ruff import has_ruff_config, parse_ruff
from codemate.exec import CompletedCommand
from codemate.model import Evidence, Finding, PhaseStatus, Scope, finding_id
from codemate.phases.base import PhaseContext, PhaseOutcome
from codemate.scope.git import classify
from codemate.scope.roots import RootFiles

__all__ = [
    "LintIssue", "has_eslint_config", "has_ruff_config", "parse_eslint", "parse_ruff", "run_lint",
]

LINT_TIMEOUT_S = 600
# cmd.exe (which runs npx.cmd on Windows) caps a command line at 8191 characters;
# the file arguments of one command stay within this, leaving room for the rest.
MAX_FILE_ARGS_CHARS = 6000


class _Stop(Exception):
    """Ends the phase early with a status and a reason."""

    def __init__(self, status: str, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _first_line(*texts: str) -> str:
    for text in texts:
        for line in text.splitlines():
            if line.strip():
                return line.strip()
    return ""


def _in_root(files: list[str], root_path: str) -> list[str]:
    prefix = f"{root_path}/" if root_path else ""
    return [f.removeprefix(prefix) for f in files]


def _config_dirs(repo: Path, root_path: str) -> list[Path]:
    """The root's directory, then each parent up to the repo top: where linters look for config."""
    parts = PurePosixPath(root_path).parts if root_path else ()
    return [repo.joinpath(*parts[:n]) for n in range(len(parts), -1, -1)]


def _chunks(files: list[str], budget: int = MAX_FILE_ARGS_CHARS) -> list[list[str]]:
    """Consecutive groups of ``files`` whose arguments (quoted, space-separated) fit in ``budget``."""
    chunks: list[list[str]] = [[]]
    size = 0
    for file in files:
        cost = len(file) + 3
        if chunks[-1] and size + cost > budget:
            chunks.append([])
            size = 0
        chunks[-1].append(file)
        size += cost
    return chunks


def _run_installed(
    ctx: PhaseContext, linter: Linter, candidates: list[list[str]], cwd: Path, known: int | None
) -> tuple[CompletedCommand | None, int | None]:
    """Run the first candidate whose tool is present (only ``known`` once one has been found)."""
    for i in [known] if known is not None else range(len(candidates)):
        result = ctx.executor.run(candidates[i], cwd=cwd, timeout=LINT_TIMEOUT_S)
        if not linter.is_missing(result.returncode, result.stdout, result.stderr):
            return result, i
    return None, known


def _lint(ctx: PhaseContext, linter: Linter, rf: RootFiles, root_dir: Path, where: str) -> list[LintIssue]:
    """Issues from every chunk of the root's files; raises ``_Stop`` when a chunk cannot be linted."""
    ov = ctx.config.test_override(rf.root.path, rf.root.language)
    issues: list[LintIssue] = []
    known: int | None = None
    for chunk in _chunks(_in_root(rf.files, rf.root.path)):
        candidates = linter.commands(ctx.repo, rf.root, chunk, ov)
        result, known = _run_installed(ctx, linter, candidates, root_dir, known)
        if result is None:
            raise _Stop("skipped", f"{linter.tool} not installed in {where}")
        if result.returncode not in linter.ok_exit_codes:
            detail = _first_line(result.stderr, result.stdout) or f"exit code {result.returncode}"
            raise _Stop("failed", f"{linter.tool} failed: {detail}")
        try:
            issues += linter.parse(json.loads(result.stdout), ctx.repo, root_dir)
        except (ValueError, KeyError, TypeError, AttributeError):
            detail = _first_line(result.stderr) or "unparseable output"
            raise _Stop("failed", f"{linter.tool} wrote no readable JSON: {detail}") from None
    return issues


def _finding(issue: LintIssue, language: str, scope: Scope) -> Finding:
    loc = issue.location
    return Finding(
        finding_id("CM-LINT", loc.file, loc.start_line, f"{issue.rule}:{issue.column}"),
        4,
        "CM-LINT",
        issue.severity,
        language,
        loc,
        scope,
        f"{issue.tool} {issue.rule}: {issue.message}",
        issue.message,
        Evidence(issue.tool, None, {"rule": issue.rule, "column": issue.column}),
    )


def run_lint(ctx: PhaseContext, rf: RootFiles) -> PhaseOutcome:
    started = time.monotonic()
    root = rf.root
    linter = ADAPTERS[root.language].linter
    root_dir = ctx.repo / root.path
    where = root.path or "."

    def outcome(status: str, reason: str | None = None, findings: list[Finding] | None = None):
        ps = PhaseStatus(
            4, root.path, linter.tool, status, reason, None, time.monotonic() - started,
            language=root.language,
        )  # fmt: skip
        return PhaseOutcome(ps, findings or [])

    if not any(linter.has_config(d) for d in _config_dirs(ctx.repo, root.path)):
        above = " or above it" if root.path else ""
        return outcome("skipped", f"no {linter.config_label} config in {where}{above}")
    try:
        issues = _lint(ctx, linter, rf, root_dir, where)
    except _Stop as stop:
        return outcome(stop.status, stop.reason)
    findings: list[Finding] = []
    for issue in issues:
        scope = classify(issue.location, ctx.changes)
        if ctx.changes.mode == "changed" and scope is not Scope.CHANGED_LINES:
            continue
        findings.append(_finding(issue, root.language, scope))
    return outcome("ran", None, findings)
