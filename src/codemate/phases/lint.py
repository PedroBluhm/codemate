"""Phase 4 lint findings from the project's own linter and config."""
from __future__ import annotations

import json
import time

from codemate.adapters import ADAPTERS
from codemate.adapters.eslint import has_eslint_config, parse_eslint
from codemate.adapters.lint import LintIssue
from codemate.adapters.ruff import has_ruff_config, parse_ruff
from codemate.model import Evidence, Finding, PhaseStatus, Scope, finding_id
from codemate.phases.base import PhaseContext, PhaseOutcome
from codemate.scope.git import classify
from codemate.scope.roots import RootFiles

__all__ = [
    "LintIssue", "has_eslint_config", "has_ruff_config", "parse_eslint", "parse_ruff", "run_lint",
]

LINT_TIMEOUT_S = 600


def _first_line(*texts: str) -> str:
    for text in texts:
        for line in text.splitlines():
            if line.strip():
                return line.strip()
    return ""


def _in_root(files: list[str], root_path: str) -> list[str]:
    prefix = f"{root_path}/" if root_path else ""
    return [f.removeprefix(prefix) for f in files]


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

    if not linter.has_config(root_dir):
        return outcome("skipped", f"no {linter.config_label} config in {where}")
    ov = ctx.config.tests.get(root.path)
    files = _in_root(rf.files, root.path)
    result = None
    for cmd in linter.commands(ctx.repo, root, files, ov):
        result = ctx.executor.run(cmd, cwd=root_dir, timeout=LINT_TIMEOUT_S)
        if not linter.is_missing(result.returncode, result.stdout, result.stderr):
            break
    else:
        return outcome("skipped", f"{linter.tool} not installed in {where}")
    if result.returncode not in linter.ok_exit_codes:
        detail = _first_line(result.stderr, result.stdout) or f"exit code {result.returncode}"
        return outcome("failed", f"{linter.tool} failed: {detail}")
    try:
        issues = linter.parse(json.loads(result.stdout), ctx.repo, root_dir)
    except (ValueError, KeyError, TypeError, AttributeError):
        detail = _first_line(result.stderr) or "unparseable output"
        return outcome("failed", f"{linter.tool} wrote no readable JSON: {detail}")
    findings: list[Finding] = []
    for issue in issues:
        scope = classify(issue.location, ctx.changes)
        if ctx.changes.mode == "changed" and scope is not Scope.CHANGED_LINES:
            continue
        findings.append(_finding(issue, root.language, scope))
    return outcome("ran", None, findings)
