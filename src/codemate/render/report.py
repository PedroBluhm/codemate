"""Build a view of a run (tool findings + agent annotations) and render it to Markdown and HTML."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import jinja2

from codemate.model import (
    PHASE_TITLES,
    RULES,
    Annotation,
    Dismissed,
    Finding,
    Location,
    PhaseStatus,
    Scope,
    Severity,
    sort_key,
)
from codemate.store import RunHandle

NOT_REVIEWED = "Not reviewed by AI"
NO_FIX = "No fix suggested"
_WEIGHT = {Severity.HIGH: 3, Severity.MEDIUM: 2, Severity.LOW: 1}
_SEVERITIES = (Severity.HIGH, Severity.MEDIUM, Severity.LOW)
_MAX_WORST_FILES = 5
_PHASES = tuple(sorted(PHASE_TITLES))


@dataclass(frozen=True)
class Entry:
    id: str
    rule: str
    label: str
    phase: int
    phase_title: str
    severity: Severity
    location: Location
    what: str
    why: str
    evidence: str
    fix: str
    inferred: bool = False
    ai_finding: bool = False

    @property
    def where(self) -> str:
        return f"{self.location.file}:{self.location.start_line}"


@dataclass(frozen=True)
class ScopeGroup:
    label: str
    entries: list[Entry]


@dataclass(frozen=True)
class PhaseSection:
    phase: int
    title: str
    count: int
    groups: list[ScopeGroup]
    empty_note: str


@dataclass(frozen=True)
class PhaseRow:
    phase: int
    title: str
    root: str
    tool: str
    status: str
    reason: str


@dataclass(frozen=True)
class SummaryRow:
    phase: int
    title: str
    high: int
    medium: int
    low: int
    total: int


@dataclass(frozen=True)
class WorstFile:
    file: str
    weight: int
    count: int


@dataclass(frozen=True)
class DismissedGroup:
    rule: str
    label: str
    count: int
    items: list[str]


@dataclass(frozen=True)
class ReportView:
    repo: str
    run_id: str
    mode: str
    base_ref: str
    base_sha: str
    head_sha: str
    dirty: bool
    roots: list[str]
    phases: list[PhaseRow]
    rows: list[SummaryRow]
    totals: SummaryRow
    worst_files: list[WorstFile]
    reviewed: int
    reviewable: int
    dismissed_count: int
    sections: list[PhaseSection]
    dismissed: list[Entry]
    skipped: list[PhaseRow] = field(default_factory=list)
    engine_dismissed: list[DismissedGroup] = field(default_factory=list)


def _covering_tests(mutants: list[dict]) -> int:
    return len({name for m in mutants for name in m.get("covered_by", [])})


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def evidence_line(f: Finding) -> str:
    if f.origin == "agent":
        return "AI finding"
    d = f.evidence.details
    if f.rule in ("CM-CPLX", "CM-LONG", "CM-PARAMS"):
        return f"lizard: CCN {d['ccn']}, {d['nloc']} NLOC, {d['params']} params"
    if f.rule == "CM-DUP":
        o = d["other"]
        return (
            f"jscpd: {d['lines']} lines duplicated with "
            f"{o['file']}:{o['start_line']}-{o['end_line']}"
        )
    if f.rule == "CM-MUT" and d.get("mutants"):
        mutants = d["mutants"]
        tests = _plural(_covering_tests(mutants), "covering test")
        if len(mutants) == 1:
            return f"{f.evidence.tool} mutant #{mutants[0]['id']} — {tests}, 0 killed it"
        ids = ", ".join(f"#{m['id']}" for m in mutants)
        return f"{f.evidence.tool} mutants {ids} — {tests}, 0 killed them"
    if f.rule == "CM-COV":
        if "mutants" in d:
            a, b = d["lines"]
            k = _plural(len(d["mutants"]), "mutant")
            return f"{f.evidence.tool}: {k} no test reaches (lines {a}–{b})"
        if "lines" in d and d.get("loaded") is False:
            return "coverage: no test loads this file"
        if "lines" in d:
            a, b = d["lines"]
            return f"coverage: lines {a}–{b} never run by any test"
        return f"coverage: {round(d['pct'])}% of lines in {d['function']} run by tests"
    if f.rule == "CM-LINT":
        rule = d.get("rule")
        return f"{f.evidence.tool} {rule}" if rule else f.evidence.tool
    return f.evidence.tool


def _entry(f: Finding, a: Annotation | None) -> Entry:
    severity, location, inferred = f.severity, f.location, False
    if a is not None:
        if a.severity_override is not None:
            severity = a.severity_override
        if a.location_override is not None:
            location, inferred = a.location_override, True
    agent = f.origin == "agent"
    if a is not None:
        why, fix = a.why, a.fix or NO_FIX
    elif agent:
        why, fix = f.message, NO_FIX
    else:
        why = fix = NOT_REVIEWED
    spec = RULES.get(f.rule)
    phase = f.phase
    if f.rule == "CM-MUT" and a is not None and a.verdict == "relevant":
        phase = 2
    return Entry(
        id=f.id,
        rule=f.rule,
        label=spec.label if spec else f.rule,
        phase=phase,
        phase_title=PHASE_TITLES.get(phase, ""),
        severity=severity,
        location=location,
        what=f.title,
        why=why,
        evidence=evidence_line(f),
        fix=fix,
        inferred=inferred,
        ai_finding=agent,
    )


def _scope_labels(mode: str) -> list[tuple[Scope, str]]:
    labels = [
        (Scope.CHANGED_LINES, "On changed lines"),
        (Scope.CHANGED_FILE, "Elsewhere in changed files"),
    ]
    if mode == "all":
        labels.append((Scope.UNCHANGED, "Unchanged files"))
    return labels


def _order(pair: tuple[Finding, Entry]) -> tuple:
    f = pair[0]
    return (sort_key(f), f.rule, f.id)


def _section(phase: int, pairs: list[tuple[Finding, Entry]], mode: str, ran: bool) -> PhaseSection:
    groups = []
    for scope, label in _scope_labels(mode):
        chosen = sorted((p for p in pairs if p[0].scope == scope), key=_order)
        if chosen:
            groups.append(ScopeGroup(label, [e for _, e in chosen]))
    if pairs:
        note = ""
    else:
        note = "No findings." if ran else "Not run — see Skipped phases."
    return PhaseSection(phase, PHASE_TITLES[phase], len(pairs), groups, note)


def root_label(root: dict) -> str:
    path = root.get("path") or "."
    language = root.get("language")
    return f"{path} ({language})" if language else path


def _phase_row(p: PhaseStatus) -> PhaseRow:
    root = root_label({"path": p.root, "language": p.language})
    return PhaseRow(p.phase, PHASE_TITLES.get(p.phase, ""), root, p.tool, p.status, " ".join((p.reason or "").split()))


def _engine_dismissed(items: list[Dismissed]) -> list[DismissedGroup]:
    groups = []
    for rule in sorted({d.rule for d in items}):
        chosen = sorted((d for d in items if d.rule == rule), key=lambda d: (d.file, d.line))
        spec = RULES.get(rule)
        lines = [f"`{d.file}:{d.line}` — {d.detail} ({d.reason})" for d in chosen]
        groups.append(DismissedGroup(rule, spec.label if spec else rule, len(chosen), lines))
    return groups


def build_view(handle: RunHandle) -> ReportView:
    info = handle.read_info()
    annotations = handle.read_annotations()
    tool = handle.read_findings()
    agent = handle.read_agent_findings()
    pairs = [(f, _entry(f, annotations.get(f.id))) for f in [*tool, *agent]]

    dismissed_pairs, active = [], []
    for f, e in pairs:
        a = annotations.get(f.id)
        (dismissed_pairs if a is not None and a.verdict == "noise" else active).append((f, e))

    counts: Counter[tuple[int, Severity]] = Counter((e.phase, e.severity) for _, e in active)
    rows = []
    for phase in _PHASES:
        h, m, lo = (counts[(phase, s)] for s in _SEVERITIES)
        rows.append(SummaryRow(phase, PHASE_TITLES[phase], h, m, lo, h + m + lo))
    totals = SummaryRow(
        -1, "Total",
        sum(r.high for r in rows), sum(r.medium for r in rows), sum(r.low for r in rows),
        sum(r.total for r in rows),
    )

    weights: Counter[str] = Counter()
    per_file: Counter[str] = Counter()
    for _, e in active:
        weights[e.location.file] += _WEIGHT[e.severity]
        per_file[e.location.file] += 1
    worst = sorted(weights, key=lambda file: (-weights[file], file))[:_MAX_WORST_FILES]

    ran_phases = {p.phase for p in info.phases if p.status == "ran"}
    sections = [
        _section(
            phase,
            [p for p in active if p[1].phase == phase],
            info.mode,
            phase in ran_phases,
        )
        for phase in _PHASES
    ]
    skipped = [_phase_row(p) for p in info.phases if p.status in ("skipped", "failed")]
    dismissed = [e for _, e in sorted(dismissed_pairs, key=_order)]
    engine_dismissed = _engine_dismissed(handle.read_dismissed())
    return ReportView(
        repo=handle.dir.resolve().parents[2].name,
        run_id=info.id,
        mode=info.mode,
        base_ref=info.base_ref,
        base_sha=info.base_sha,
        head_sha=info.head_sha,
        dirty=info.dirty,
        roots=[root_label(r) for r in info.roots],
        phases=[_phase_row(p) for p in info.phases],
        rows=rows,
        totals=totals,
        worst_files=[WorstFile(file, weights[file], per_file[file]) for file in worst],
        reviewed=sum(1 for f in tool if f.id in annotations) + len(agent),
        reviewable=len(tool) + len(agent),
        dismissed_count=len(dismissed),
        sections=sections,
        dismissed=dismissed,
        skipped=skipped,
        engine_dismissed=engine_dismissed,
    )


def _env(autoescape: bool) -> jinja2.Environment:
    return jinja2.Environment(
        loader=jinja2.PackageLoader("codemate", "render/templates"),
        autoescape=autoescape,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        undefined=jinja2.StrictUndefined,
    )


def render_reports(handle: RunHandle) -> tuple[Path, Path]:
    view = build_view(handle)
    md_path = handle.dir / "report.md"
    html_path = handle.dir / "report.html"
    md = _env(False).get_template("report.md.j2").render(v=view)
    html = _env(True).get_template("report.html.j2").render(v=view)
    md_path.write_text(md, encoding="utf-8", newline="\n")
    html_path.write_text(html, encoding="utf-8", newline="\n")
    return md_path, html_path
