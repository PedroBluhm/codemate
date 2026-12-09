"""Shared types: findings, annotations, run metadata and the rule registry."""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any, Literal


class Severity(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Scope(StrEnum):
    CHANGED_LINES = "changed_lines"
    CHANGED_FILE = "changed_file"
    UNCHANGED = "unchanged"


@dataclass(frozen=True)
class Location:
    file: str
    start_line: int
    end_line: int
    function: str | None = None


@dataclass(frozen=True)
class Evidence:
    tool: str
    raw_ref: str | None
    details: dict[str, Any]


@dataclass(frozen=True)
class Finding:
    id: str
    phase: int
    rule: str
    severity: Severity
    language: str | None
    location: Location
    scope: Scope
    title: str
    message: str
    evidence: Evidence
    origin: Literal["tool", "agent"] = "tool"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["severity"] = str(self.severity)
        d["scope"] = str(self.scope)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Finding:
        return cls(
            id=d["id"],
            phase=d["phase"],
            rule=d["rule"],
            severity=Severity(d["severity"]),
            language=d["language"],
            location=Location(**d["location"]),
            scope=Scope(d["scope"]),
            title=d["title"],
            message=d["message"],
            evidence=Evidence(**d["evidence"]),
            origin=d.get("origin", "tool"),
        )


@dataclass(frozen=True)
class Annotation:
    finding_id: str
    verdict: Literal["relevant", "noise"]
    why: str
    fix: str | None
    severity_override: Severity | None = None
    location_override: Location | None = None
    author: str = "agent"
    created_at: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        if self.severity_override is not None:
            d["severity_override"] = str(self.severity_override)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> Annotation:
        sev = d.get("severity_override")
        loc = d.get("location_override")
        return cls(
            finding_id=d["finding_id"],
            verdict=d["verdict"],
            why=d["why"],
            fix=d["fix"],
            severity_override=Severity(sev) if sev is not None else None,
            location_override=Location(**loc) if loc is not None else None,
            author=d.get("author", "agent"),
            created_at=d.get("created_at", ""),
        )


@dataclass
class PhaseStatus:
    phase: int
    root: str | None
    tool: str
    status: Literal["pending", "running", "ran", "skipped", "failed"]
    reason: str | None = None
    tool_version: str | None = None
    duration_s: float | None = None
    # A root is its path *and* its language: a TypeScript and a Python root can share a directory.
    language: str | None = None
    # Batch progress of a phase that runs in batches: keys ``total``, ``done`` and ``failed``.
    batches: dict[str, int] | None = None


@dataclass(frozen=True)
class Dismissed:
    """An item the engine dropped on its own (not a finding), kept so the report can say why."""

    rule: str
    file: str
    line: int
    reason: str
    detail: str
    tool: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Dismissed:
        return cls(d["rule"], d["file"], d["line"], d["reason"], d["detail"], d["tool"])


@dataclass
class RunInfo:
    id: str
    state: Literal["running", "ended"]
    mode: Literal["changed", "all"]
    base_ref: str
    base_sha: str
    head_sha: str
    dirty: bool
    roots: list[dict]
    phases: list[PhaseStatus]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> RunInfo:
        return cls(
            id=d["id"],
            state=d["state"],
            mode=d["mode"],
            base_ref=d["base_ref"],
            base_sha=d["base_sha"],
            head_sha=d["head_sha"],
            dirty=d["dirty"],
            roots=list(d["roots"]),
            phases=[PhaseStatus(**p) for p in d["phases"]],
        )


@dataclass(frozen=True)
class RuleSpec:
    phase: int
    default_severity: Severity
    label: str


RULES: dict[str, RuleSpec] = {
    "CM-CPLX": RuleSpec(0, Severity.MEDIUM, "Cyclomatic complexity"),
    "CM-MUT": RuleSpec(1, Severity.HIGH, "Surviving mutant"),
    "CM-LONG": RuleSpec(3, Severity.LOW, "Long function"),
    "CM-PARAMS": RuleSpec(3, Severity.LOW, "Too many parameters"),
    "CM-DUP": RuleSpec(3, Severity.MEDIUM, "Duplicated code"),
    "CM-SMELL-AI": RuleSpec(3, Severity.MEDIUM, "Design smell"),
    "CM-COV": RuleSpec(4, Severity.MEDIUM, "Uncovered changed lines"),
    "CM-LINT": RuleSpec(4, Severity.MEDIUM, "Lint"),
    "CM-CONV": RuleSpec(4, Severity.MEDIUM, "Convention break"),
    "CM-N1": RuleSpec(5, Severity.HIGH, "N+1 query"),
    "CM-QCOUNT": RuleSpec(5, Severity.MEDIUM, "Query count"),
    "CM-N1-SUSPECT": RuleSpec(5, Severity.LOW, "Suspected N+1"),
}

AGENT_RULES: frozenset[str] = frozenset({"CM-SMELL-AI", "CM-CONV", "CM-N1-SUSPECT"})

PHASE_TITLES: dict[int, str] = {
    0: "Cyclomatic complexity",
    1: "Mutation testing",
    2: "Relevant mutants",
    3: "Bad smells",
    4: "Coverage and good practices",
    5: "N+1 queries",
}

_SCOPE_ORDER = {Scope.CHANGED_LINES: 0, Scope.CHANGED_FILE: 1, Scope.UNCHANGED: 2}
_SEVERITY_ORDER = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}


def finding_id(rule: str, file: str, anchor: int, key: str) -> str:
    digest = hashlib.sha1(f"{rule}|{file}|{anchor}|{key}".encode()).hexdigest()
    return f"{rule}-{digest[:8]}"


def sort_key(f: Finding) -> tuple:
    return (
        _SCOPE_ORDER[f.scope],
        _SEVERITY_ORDER[f.severity],
        f.location.file,
        f.location.start_line,
    )
