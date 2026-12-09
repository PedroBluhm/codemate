from __future__ import annotations

from codemate.config import Thresholds
from codemate.coverage.findings import coverage_findings
from codemate.model import Scope, Severity, finding_id
from codemate.phases.lizard_metrics import FunctionMetrics
from codemate.scope.git import ChangeSet


def cs(mode, files, changed):
    return ChangeSet(mode, "main", "b", "h", False, files, changed)


def fm(name, a, b):
    return FunctionMetrics(name, a, b, 1, b - a, 0)


def test_changed_mode_reports_uncovered_block():
    changes = cs("changed", ["a.py"], {"a.py": {10, 11, 13, 14}})
    cov = {"a.py": {10: 0, 11: 0, 13: 0, 14: 3}}
    [f] = coverage_findings(cov, changes, ["a.py"], {}, Thresholds(), "python")
    assert f.rule == "CM-COV"
    assert f.phase == 4
    assert f.severity == Severity.MEDIUM
    assert f.language == "python"
    assert f.title == "Uncovered changed lines 10–13"
    assert f.id == finding_id("CM-COV", "a.py", 10, "10-13")
    assert f.location.start_line == 10 and f.location.end_line == 13
    assert f.scope == Scope.CHANGED_LINES
    assert f.evidence.tool == "coverage"
    assert f.evidence.raw_ref is None
    assert f.evidence.details == {"lines": [10, 13]}


def test_changed_file_missing_from_lcov_is_reported():
    changes = cs("changed", ["a.py"], {"a.py": {5, 9, 7}})
    [f] = coverage_findings({}, changes, ["a.py"], {}, Thresholds(), "python")
    assert f.title == "No test loads this file"
    assert f.id == finding_id("CM-COV", "a.py", 5, "unloaded")
    assert f.evidence.details == {"lines": [5, 9], "loaded": False}
    assert (f.location.start_line, f.location.end_line) == (5, 9)


def test_changed_mode_ignores_unchanged_non_source_and_renamed_files():
    changes = cs("changed", ["a.py", "t.py", "r.py"], {"a.py": {1}, "t.py": {1}, "r.py": set()})
    out = coverage_findings({}, changes, ["a.py", "r.py", "other.py"], {}, Thresholds(), "python")
    assert [f.location.file for f in out] == ["a.py"]


def test_changed_mode_fully_covered_yields_nothing():
    changes = cs("changed", ["a.py"], {"a.py": {1, 2}})
    assert coverage_findings({"a.py": {1: 1, 2: 4}}, changes, ["a.py"], {}, Thresholds(), "python") == []


def test_all_mode_reports_functions_below_80_percent():
    changes = cs("all", ["a.py"], {})
    cov = {"a.py": {1: 1, 2: 0, 3: 0, 4: 0, 5: 1, 6: 1, 7: 1, 8: 1, 9: 1, 10: 1}}
    funcs = {"a.py": [fm("low", 1, 5), fm("high", 6, 10), fm("none", 20, 25)]}
    out = coverage_findings(cov, changes, ["a.py"], funcs, Thresholds(), "python")
    assert len(out) == 1
    f = out[0]
    assert f.title == "`low` is 40% covered"
    assert f.id == finding_id("CM-COV", "a.py", 1, "low")
    assert f.evidence.details == {"pct": 40.0, "function": "low"}
    assert (f.location.start_line, f.location.end_line, f.location.function) == (1, 5, "low")
    assert f.scope == Scope.UNCHANGED


def test_all_mode_exactly_at_threshold_is_not_reported():
    changes = cs("all", ["a.py"], {})
    cov = {"a.py": {1: 1, 2: 1, 3: 1, 4: 1, 5: 0}}
    assert coverage_findings(cov, changes, ["a.py"], {"a.py": [fm("f", 1, 5)]}, Thresholds(), "python") == []


def test_all_mode_file_absent_from_lcov_is_zero_percent_per_function():
    changes = cs("all", ["a.py"], {})
    funcs = {"a.py": [fm("f", 1, 3), fm("g", 5, 9)]}
    out = coverage_findings({}, changes, ["a.py"], funcs, Thresholds(), "python")
    assert [f.title for f in out] == ["`f` is 0% covered", "`g` is 0% covered"]
