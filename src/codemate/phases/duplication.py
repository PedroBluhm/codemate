"""Phase 3 duplicated-code findings from jscpd."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from codemate.coverage.lcov import repo_relative
from codemate.model import (
    Evidence,
    Finding,
    Location,
    PhaseStatus,
    Scope,
    Severity,
    finding_id,
)
from codemate.phases.base import PhaseContext, PhaseOutcome
from codemate.scope.git import ChangeSet, classify
from codemate.scope.roots import RootFiles, language_of

JSCPD_TIMEOUT_S = 600
_ALWAYS_IGNORED = ("**/node_modules/**", "**/.venv/**", "**/dist/**", "**/.codemate/**")


@dataclass(frozen=True)
class Duplicate:
    a: Location
    b: Location
    lines: int
    tokens: int


def _side(side: dict, repo: Path, cwd: Path) -> Location | None:
    # jscpd writes native separators; "\" must not survive into a repo-relative path.
    file = repo_relative(str(side["name"]).replace("\\", "/"), repo, cwd)
    if file is None:
        return None
    return Location(file, int(side["start"]), int(side["end"]))


def parse_jscpd(report: dict, repo: Path, cwd: Path) -> list[Duplicate]:
    """Clone pairs from a jscpd JSON report, with repo-relative paths; outside-repo pairs are dropped."""
    duplicates: list[Duplicate] = []
    for clone in report.get("duplicates", []):
        a = _side(clone["firstFile"], repo, cwd)
        b = _side(clone["secondFile"], repo, cwd)
        if a is None or b is None:
            continue
        duplicates.append(Duplicate(a, b, int(clone["lines"]), int(clone["tokens"])))
    return duplicates


def _changed_side(d: Duplicate, changes: ChangeSet) -> tuple[Location, Location] | None:
    """(located, other) for a duplicate that touches changed lines, else None."""
    touched = [
        (loc, other)
        for loc, other in ((d.a, d.b), (d.b, d.a))
        if classify(loc, changes) == Scope.CHANGED_LINES
    ]
    if not touched:
        return None
    return min(touched, key=lambda pair: (pair[0].file, pair[0].start_line))


def _finding(d: Duplicate, loc: Location, other: Location, language: str, changes: ChangeSet) -> Finding:
    where = f"{other.file}:{other.start_line}"
    details = {
        "other": {"file": other.file, "start_line": other.start_line, "end_line": other.end_line},
        "lines": d.lines,
        "tokens": d.tokens,
    }
    return Finding(
        finding_id("CM-DUP", loc.file, loc.start_line, where),
        3,
        "CM-DUP",
        Severity.MEDIUM,
        language,
        loc,
        classify(loc, changes),
        f"Duplicated code ({d.lines} lines) with {where}",
        f"{d.lines} lines ({d.tokens} tokens) duplicate {where}",
        Evidence("jscpd", None, details),
    )


def duplicate_findings(
    duplicates: list[Duplicate], changes: ChangeSet, language: str
) -> list[Finding]:
    findings: list[Finding] = []
    for d in duplicates:
        if changes.mode == "all":
            located: tuple[Location, Location] | None = (d.a, d.b)
        else:
            located = _changed_side(d, changes)
        if located is not None:
            # By file, not root: two roots in one directory both scan it and must agree.
            lang = language_of(located[0].file) or language
            findings.append(_finding(d, *located, lang, changes))
    return findings


def _first_line(*texts: str) -> str:
    for text in texts:
        for line in text.splitlines():
            if line.strip():
                return line.strip()
    return ""


def run_jscpd(ctx: PhaseContext, rf: RootFiles) -> PhaseOutcome:
    started = time.monotonic()
    root = rf.root
    root_dir = ctx.repo / root.path

    def outcome(status: str, reason: str | None = None, findings: list[Finding] | None = None):
        ps = PhaseStatus(
            3, root.path, "jscpd", status, reason, None, time.monotonic() - started,
            language=root.language,
        )  # fmt: skip
        return PhaseOutcome(ps, findings or [])

    out_dir = ctx.run.raw_dir("jscpd", root.slug)
    ignore = ",".join([*ctx.config.ignore, *_ALWAYS_IGNORED])
    cmd = [
        "npx", "--yes", "jscpd@4", "--silent", "--reporters", "json",
        "--output", str(out_dir),
        "--min-tokens", str(ctx.config.thresholds.duplication_min_tokens),
        "--ignore", ignore, ".",
    ]  # fmt: skip
    result = ctx.executor.run(cmd, cwd=root_dir, timeout=JSCPD_TIMEOUT_S)
    if result.returncode == 127:
        return outcome("skipped", "npx not found (Node.js required for jscpd)")
    if result.returncode != 0:
        detail = _first_line(result.stderr, result.stdout) or f"exit code {result.returncode}"
        return outcome("failed", f"jscpd failed: {detail}")
    try:
        report = json.loads((out_dir / "jscpd-report.json").read_text(encoding="utf-8"))
        duplicates = parse_jscpd(report, ctx.repo, root_dir)
    except (OSError, ValueError, KeyError, TypeError):
        return outcome("failed", "jscpd wrote no readable report")
    return outcome("ran", None, duplicate_findings(duplicates, ctx.changes, root.language))
