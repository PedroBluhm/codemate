"""Report rendering: golden Markdown, self-contained HTML, merge rules."""
from __future__ import annotations

from pathlib import Path

import pytest

from codemate.model import (
    Annotation,
    Evidence,
    Finding,
    Location,
    PhaseStatus,
    RunInfo,
    Scope,
    Severity,
)
from codemate.render import build_view, evidence_line, render_reports
from codemate.store import RunStore

GOLDEN = Path(__file__).parent / "golden" / "report.md"
PARTIAL = "1 of 2 test files failed; coverage is partial"


def _finding(id, phase, rule, sev, file, line, scope, title, tool, details, origin="tool"):
    return Finding(
        id, phase, rule, sev, "python", Location(file, line, line + 4), scope, title,
        f"message for {id}", Evidence(tool, None, details), origin,
    )


CPLX = _finding(
    "CM-CPLX-3f9a1c2e", 0, "CM-CPLX", Severity.MEDIUM, "billing/rules.py", 12,
    Scope.CHANGED_LINES, "Cyclomatic complexity 14 in `classify`", "lizard",
    {"ccn": 14, "nloc": 31, "params": 6},
)
DUP = _finding(
    "CM-DUP-aaaa0001", 3, "CM-DUP", Severity.MEDIUM, "billing/tax.py", 40,
    Scope.CHANGED_FILE, "Duplicated code (12 lines) with billing/vat.py:7", "jscpd",
    {"other": {"file": "billing/vat.py", "start_line": 7, "end_line": 18}, "lines": 12, "tokens": 90},
)
COV = _finding(
    "CM-COV-bbbb0002", 4, "CM-COV", Severity.MEDIUM, "billing/rules.py", 30,
    Scope.CHANGED_LINES, "Uncovered changed lines 30–34", "coverage", {"lines": [30, 34]},
)
LINT = _finding(
    "CM-LINT-cccc0003", 4, "CM-LINT", Severity.LOW, "billing/tax.py", 3,
    Scope.CHANGED_LINES, "ruff E501: line too long (x < y & z)", "ruff", {"rule": "E501", "column": 9},
)
SMELL = _finding(
    "CM-SMELL-AI-dddd0004", 3, "CM-SMELL-AI", Severity.HIGH, "billing/rules.py", 50,
    Scope.CHANGED_LINES, "God function mixes tax and discounts", "agent", {}, origin="agent",
)


@pytest.fixture
def run_dir(tmp_path):
    info = RunInfo(
        "2026-12-08T10-00-00Z", "ended", "changed", "main", "a" * 40, "b" * 40, False,
        [{"path": "", "language": "python"}],
        [
            PhaseStatus(0, "", "lizard", "ran", language="python"),
            PhaseStatus(1, None, "mutmut", "skipped", "mutation testing not configured"),
            PhaseStatus(3, "", "jscpd", "ran", language="python"),
            PhaseStatus(4, "", "coverage", "ran", PARTIAL, language="python"),
            PhaseStatus(4, "", "ruff", "ran", language="python"),
        ],
    )
    handle = RunStore(tmp_path / "repo").create_run(info)
    handle.append_findings([CPLX, DUP, COV, LINT])
    handle.append_agent_finding(SMELL)
    handle.append_annotation(Annotation(
        CPLX.id, "relevant", "Branches nest four levels deep.", "Split by customer tier.",
        severity_override=Severity.HIGH, location_override=Location("billing/rules.py", 14, 40),
    ))
    handle.append_annotation(Annotation(COV.id, "noise", "Generated stub, never executed.", None))
    return handle


def test_markdown_matches_golden(run_dir):
    md, _ = render_reports(run_dir)
    assert md.read_text(encoding="utf-8") == GOLDEN.read_text(encoding="utf-8")


def test_html_is_self_contained(run_dir):
    _, html = render_reports(run_dir)
    text = html.read_text(encoding="utf-8")
    assert "<link" not in text and "<script" not in text
    assert "http://" not in text and "https://" not in text
    assert "prefers-color-scheme" in text


def test_html_escapes_finding_text(run_dir):
    _, html = render_reports(run_dir)
    text = html.read_text(encoding="utf-8")
    assert "x &lt; y &amp; z" in text and "x < y" not in text


def test_html_contains_every_finding_id(run_dir):
    _, html = render_reports(run_dir)
    text = html.read_text(encoding="utf-8")
    for f in (CPLX, DUP, COV, LINT, SMELL):
        assert f.id in text


def test_html_opens_high_severity_entries_only(run_dir):
    _, html = render_reports(run_dir)
    text = html.read_text(encoding="utf-8")
    assert text.count("<details open") == 2  # overridden CPLX and the agent smell
    assert text.count("<details") == 4  # COV is dismissed


def test_noise_goes_to_dismissed_with_reason(run_dir):
    view = build_view(run_dir)
    assert [e.id for e in view.dismissed] == [COV.id]
    assert view.dismissed[0].why == "Generated stub, never executed."
    assert view.dismissed_count == 1
    active = [e.id for s in view.sections for g in s.groups for e in g.entries]
    assert COV.id not in active
    assert view.totals.total == 4


def test_unannotated_entry_says_not_reviewed_by_ai(run_dir):
    view = build_view(run_dir)
    dup = next(e for s in view.sections for g in s.groups for e in g.entries if e.id == DUP.id)
    assert dup.why == "Not reviewed by AI" and dup.fix == "Not reviewed by AI"


def test_severity_and_location_overrides_apply_and_mark_inferred(run_dir):
    view = build_view(run_dir)
    cplx = next(e for s in view.sections for g in s.groups for e in g.entries if e.id == CPLX.id)
    assert cplx.severity == Severity.HIGH
    assert cplx.where == "billing/rules.py:14" and cplx.inferred
    md, _ = render_reports(run_dir)
    assert "· *inferred*" in md.read_text(encoding="utf-8")


def test_agent_finding_is_labelled_and_counts_as_reviewed(run_dir):
    view = build_view(run_dir)
    assert (view.reviewed, view.reviewable) == (3, 5)
    smell = next(e for s in view.sections for g in s.groups for e in g.entries if e.id == SMELL.id)
    assert smell.ai_finding and smell.evidence == "AI finding"


def test_skipped_phase_listed_with_reason(run_dir):
    md, html = render_reports(run_dir)
    assert "mutation testing not configured" in md.read_text(encoding="utf-8")
    assert "mutation testing not configured" in html.read_text(encoding="utf-8")


def test_reason_on_a_ran_phase_is_in_the_phases_table(run_dir):
    md, html = render_reports(run_dir)
    assert f"| . (python) | coverage | ran | {PARTIAL} |" in md.read_text(encoding="utf-8")
    assert f"<td>coverage</td><td>ran</td><td>{PARTIAL}</td>" in html.read_text(encoding="utf-8")


def test_pipe_in_a_reason_does_not_break_the_markdown_table(tmp_path):
    info = RunInfo("r", "ended", "changed", "main", "a", "b", False, [],
                   [PhaseStatus(0, "", "lizard", "ran", "lizard failed on: a|b.py")])
    md, _ = render_reports(RunStore(tmp_path / "repo").create_run(info))
    assert r"| lizard | ran | lizard failed on: a\|b.py |" in md.read_text(encoding="utf-8")


def test_phase_without_findings_notes_ran_or_not_run(run_dir):
    sections = {s.phase: s for s in build_view(run_dir).sections}
    assert sorted(sections) == [0, 1, 2, 3, 4, 5]
    assert sections[1].empty_note == "Not run — see Skipped phases."
    assert sections[5].empty_note == "Not run — see Skipped phases."
    assert sections[0].empty_note == ""


def test_worst_files_weighted_and_capped(tmp_path):
    info = RunInfo("r", "ended", "changed", "main", "a", "b", False, [], [])
    handle = RunStore(tmp_path / "repo").create_run(info)
    handle.append_findings([
        _finding(f"CM-CPLX-{i:08d}", 0, "CM-CPLX", Severity.LOW, f"f{i}.py", 1,
                 Scope.CHANGED_LINES, "t", "lizard", {"ccn": 1, "nloc": 1, "params": 1})
        for i in (7, 6, 5, 4, 3, 2, 1)
    ])
    worst = build_view(handle).worst_files
    assert [w.file for w in worst] == ["f1.py", "f2.py", "f3.py", "f4.py", "f5.py"]


def test_all_mode_adds_unchanged_subsection_and_omits_empty_ones(tmp_path):
    info = RunInfo("r", "ended", "all", "main", "a", "b", False, [], [PhaseStatus(0, "", "lizard", "ran")])
    handle = RunStore(tmp_path / "repo").create_run(info)
    handle.append_findings([
        _finding("CM-CPLX-00000001", 0, "CM-CPLX", Severity.LOW, "u.py", 1, Scope.UNCHANGED,
                 "t", "lizard", {"ccn": 1, "nloc": 1, "params": 1})
    ])
    section = build_view(handle).sections[0]
    assert [g.label for g in section.groups] == ["Unchanged files"]


@pytest.mark.parametrize(
    ("finding", "line"),
    [
        (CPLX, "lizard: CCN 14, 31 NLOC, 6 params"),
        (DUP, "jscpd: 12 lines duplicated with billing/vat.py:7-18"),
        (COV, "coverage: lines 30–34 never run by any test"),
        (LINT, "ruff E501"),
        (SMELL, "AI finding"),
    ],
)
def test_evidence_line(finding, line):
    assert evidence_line(finding) == line


def test_evidence_line_coverage_variants():
    unloaded = _finding("CM-COV-1", 4, "CM-COV", Severity.MEDIUM, "a.py", 1, Scope.CHANGED_LINES,
                        "t", "coverage", {"lines": [1, 5], "loaded": False})
    pct = _finding("CM-COV-2", 4, "CM-COV", Severity.MEDIUM, "a.py", 1, Scope.UNCHANGED,
                   "t", "coverage", {"pct": 40.0, "function": "f"})
    assert evidence_line(unloaded) == "coverage: no test loads this file"
    assert evidence_line(pct) == "coverage: 40% of lines in f run by tests"
