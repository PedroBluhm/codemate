from __future__ import annotations

from codemate.adapters.mutation import Mutant, MutantStatus
from codemate.config import DEFAULT_CLASS_STRING_PATTERN
from codemate.model import Dismissed, Location, Scope, Severity, finding_id
from codemate.mutation.findings import MutationTally, mutation_findings
from codemate.scope.git import ChangeSet

S, K, NC, T = (
    MutantStatus.SURVIVED,
    MutantStatus.KILLED,
    MutantStatus.NO_COVERAGE,
    MutantStatus.TIMEOUT,
)
CHANGES = ChangeSet("changed", "main", "b", "h", False, ["src/a.ts"], {"src/a.ts": {10, 11, 12}})


def m(id, line, status, mutator="EqualityOperator", original="total > 0", replacement="total >= 0",
      col=5, end_line=None, covered=("billing > totals",), string_literal=False):
    return Mutant(id, "src/a.ts", line, col, end_line or line, col + 9, mutator, original, replacement,
                  status, covered, (), string_literal=string_literal)


def run(mutants, gaps=(), pattern=""):
    return mutation_findings(mutants, CHANGES, "typescript", "raw/mutation/root-typescript/batch-1.json",
                             list(gaps), pattern, "stryker")


def test_survivors_on_one_line_make_one_high_finding():
    out = run([m("1", 10, S), m("2", 10, S, original="a", replacement="b", col=20), m("3", 10, K)])
    [f] = out.findings
    assert (f.id, f.phase, f.severity, f.scope) == (finding_id("CM-MUT", "src/a.ts", 10, ""), 1, Severity.HIGH, Scope.CHANGED_LINES)
    assert f.title == "2 surviving mutants: `total > 0` → `total >= 0` and 1 more"
    assert [d["id"] for d in f.evidence.details["mutants"]] == ["1", "2"]
    assert (out.tally.survived, out.tally.killed) == (2, 1)


def test_a_survivor_off_the_changed_lines_is_medium():
    [f] = run([m("1", 40, S)]).findings
    assert (f.severity, f.scope) == (Severity.MEDIUM, Scope.CHANGED_FILE)
    assert f.message == "No test failed when `total > 0` became `total >= 0` on line 40"


def test_killed_timed_out_and_errors_are_only_counted():
    out = run([m("1", 10, K), m("2", 11, T), m("3", 12, MutantStatus.ERROR)])
    assert out.findings == [] and (out.tally.killed, out.tally.timeout, out.tally.errors) == (1, 1, 1)


def test_no_coverage_inside_a_coverage_gap_is_only_counted():
    out = run([m("1", 11, NC)], gaps=[Location("src/a.ts", 11, 12)])
    assert out.findings == [] and out.tally.no_coverage == 1


def test_no_coverage_on_a_covered_line_becomes_partial_coverage():
    out = run([m("1", 10, NC, mutator="BlockStatement", original="{ return 1; }", replacement="{}", end_line=12)],
              gaps=[Location("src/a.ts", 20, 21)])
    [f] = out.findings
    assert (f.rule, f.phase, f.id) == ("CM-COV", 4, finding_id("CM-COV", "src/a.ts", 10, "mutants"))
    assert f.title == "Line 10: a mutant no test reaches"
    assert f.evidence.details["lines"] == [10, 12] and f.evidence.details["partial"] is True


def test_class_string_mutants_are_dismissed_not_reported():
    out = run([m("1", 10, S, mutator="StringLiteral", original='"h-4 w-4"', replacement='""', string_literal=True)],
              pattern=DEFAULT_CLASS_STRING_PATTERN)
    assert out.findings == [] and out.tally.dismissed == 1
    assert out.dismissed == [Dismissed("CM-MUT", "src/a.ts", 10, "class-string mutant", '`"h-4 w-4"` → `""`', "stryker")]


def test_an_empty_pattern_turns_the_filter_off():
    out = run([m("1", 10, S, mutator="StringLiteral", original='"h-4"', replacement='""', string_literal=True)],
              pattern="")
    assert [f.rule for f in out.findings] == ["CM-MUT"]


def test_the_class_string_filter_reads_the_adapters_flag_not_the_mutator_name():
    # Only the adapter knows its tool's names: a string-literal mutant is whatever it flags as one.
    flagged = m("1", 10, S, mutator="StringMutation", original='"h-4 w-4"', replacement='""', string_literal=True)
    unflagged = m("2", 11, S, mutator="StringLiteral", original='"h-4 w-4"', replacement='""')
    out = run([flagged, unflagged], pattern=DEFAULT_CLASS_STRING_PATTERN)
    assert [d.line for d in out.dismissed] == [10]
    assert [(f.rule, f.location.start_line) for f in out.findings] == [("CM-MUT", 11)]


def test_mutant_text_is_collapsed_and_cut():
    [f] = run([m("1", 10, S, original="a\n      b", replacement="x" * 70)]).findings
    assert f.title == "Surviving mutant: `a b` → `" + "x" * 60 + "…`"


def test_tally_summary():
    assert MutationTally(3, 2, 0, 1, 0, 1).summary() == \
        "3 killed, 2 survived, 0 timed out, 1 no coverage, 0 errors; 1 dismissed as class strings"
