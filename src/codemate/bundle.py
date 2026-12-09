"""Context bundle for one finding: header, location, annotated code excerpt, evidence."""
from __future__ import annotations

import json
from pathlib import Path

from codemate.model import Finding, Location
from codemate.scope.git import ChangeSet
from codemate.store import RunHandle

CONTEXT_LINES = 10
_MAX_TESTS_SHOWN = 5


class UnknownFinding(Exception):
    pass


def all_findings(handle: RunHandle) -> list[Finding]:
    return [*handle.read_findings(), *handle.read_agent_findings()]


def excerpt(repo: Path, loc: Location, changed: set[int]) -> str:
    try:
        text = (repo / loc.file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return f"(file not found: {loc.file})"
    src = text.splitlines()
    first = max(1, loc.start_line - CONTEXT_LINES)
    last = min(len(src), loc.end_line + CONTEXT_LINES)
    width = len(str(last))
    rows = [
        f"{'> ' if n in changed else '  '}{n:>{width}}  {src[n - 1]}".rstrip()
        for n in range(first, last + 1)
    ]
    return "\n".join(rows)


def _location_text(loc: Location) -> str:
    span = str(loc.start_line) if loc.end_line == loc.start_line else f"{loc.start_line}-{loc.end_line}"
    where = f"{loc.file}:{span}"
    return f"{where} ({loc.function})" if loc.function else where


def context_bundle(handle: RunHandle, repo: Path, finding_id: str) -> str:
    finding = next((f for f in all_findings(handle) if f.id == finding_id), None)
    if finding is None:
        raise UnknownFinding(finding_id)
    changes = ChangeSet.from_dict(handle.read_json("changes.json"))

    def code(loc: Location) -> str:
        return excerpt(repo, loc, changes.changed_lines.get(loc.file, set()))

    out = [
        f"{finding.id}  {finding.rule}  {finding.severity}  {finding.scope}",
        finding.title,
        f"location: {_location_text(finding.location)}",
        "",
        code(finding.location),
    ]
    other = finding.evidence.details.get("other") if finding.rule == "CM-DUP" else None
    if isinstance(other, dict):
        loc = Location(other["file"], other["start_line"], other["end_line"])
        out += ["", f"other location: {_location_text(loc)}", "", code(loc)]
    mutants = finding.evidence.details.get("mutants") if finding.rule in ("CM-MUT", "CM-COV") else None
    if mutants:
        out += ["", "mutants:", *_mutant_lines(mutants)]
    out += ["", "evidence:", _indent(json.dumps(finding.evidence.details, indent=2, ensure_ascii=False))]
    return "\n".join(out)


def _mutant_lines(mutants: list[dict]) -> list[str]:
    out = []
    for m in mutants:
        names = m.get("covered_by", [])
        n = len(names)
        out.append(
            f"  #{m['id']} {m['mutator']} at {m['line']}:{m['column']}, "
            f"covered by {n} test{'' if n == 1 else 's'}"
        )
        out += [f"      - {line}" for line in m["original"].splitlines() or [""]]
        out += [f"      + {line}" for line in m["replacement"].splitlines() or [""]]
        if names:
            more = f" (+{n - _MAX_TESTS_SHOWN} more)" if n > _MAX_TESTS_SHOWN else ""
            out.append(f"      tests: {'; '.join(names[:_MAX_TESTS_SHOWN])}{more}")
    return out


def _indent(text: str) -> str:
    return "\n".join("  " + line for line in text.splitlines())
