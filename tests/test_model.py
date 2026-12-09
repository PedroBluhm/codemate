from codemate.model import (
    AGENT_RULES,
    RULES,
    Annotation,
    Evidence,
    Finding,
    Location,
    PhaseStatus,
    RunInfo,
    Scope,
    Severity,
    finding_id,
    sort_key,
)


def make_finding(rule="CM-CPLX", severity=Severity.MEDIUM, scope=Scope.CHANGED_LINES,
                 file="src/a.ts", line=10):
    return Finding(
        id=finding_id(rule, file, line, "k"),
        phase=RULES[rule].phase,
        rule=rule,
        severity=severity,
        language="typescript",
        location=Location(file=file, start_line=line, end_line=line + 3, function="f"),
        scope=scope,
        title="t",
        message="m",
        evidence=Evidence(tool="lizard", raw_ref=None, details={"ccn": 12}),
    )


def test_finding_id_is_stable_and_prefixed():
    a = finding_id("CM-CPLX", "src/a.ts", 10, "invoice")
    assert a == finding_id("CM-CPLX", "src/a.ts", 10, "invoice")
    assert a.startswith("CM-CPLX-") and len(a) == len("CM-CPLX-") + 8
    assert a != finding_id("CM-CPLX", "src/a.ts", 11, "invoice")


def test_finding_round_trips_through_dict():
    f = make_finding(rule="CM-DUP", severity=Severity.MEDIUM)
    assert Finding.from_dict(f.to_dict()) == f


def test_finding_dict_uses_plain_string_enums():
    d = make_finding().to_dict()
    assert d["severity"] == "medium" and type(d["severity"]) is str
    assert d["scope"] == "changed_lines" and type(d["scope"]) is str
    assert d["origin"] == "tool"


def test_sort_key_orders_scope_then_severity_then_file_then_line():
    fs = [make_finding(scope=Scope.CHANGED_FILE, severity=Severity.HIGH, file="a", line=1),
          make_finding(scope=Scope.CHANGED_LINES, severity=Severity.LOW, file="z", line=9),
          make_finding(scope=Scope.CHANGED_LINES, severity=Severity.HIGH, file="b", line=5),
          make_finding(scope=Scope.CHANGED_LINES, severity=Severity.HIGH, file="b", line=2)]
    ordered = sorted(fs, key=sort_key)
    assert [(f.location.file, f.location.start_line) for f in ordered] == [("b", 2), ("b", 5), ("z", 9), ("a", 1)]


def test_rules_registry_matches_spec():
    assert RULES["CM-CPLX"].phase == 0 and RULES["CM-MUT"].phase == 1
    assert {r for r, s in RULES.items() if s.phase == 3} == {"CM-LONG", "CM-PARAMS", "CM-DUP", "CM-SMELL-AI"}
    assert AGENT_RULES == {"CM-SMELL-AI", "CM-CONV", "CM-N1-SUSPECT"}
    assert len(RULES) == 12
    assert RULES["CM-MUT"].default_severity is Severity.HIGH
    assert RULES["CM-N1-SUSPECT"].default_severity is Severity.LOW


def test_annotation_round_trips_through_dict():
    a = Annotation(finding_id="CM-DUP-1", verdict="relevant", why="w", fix=None,
                   severity_override=Severity.HIGH,
                   location_override=Location("a", 1, 2), created_at="2026-12-08")
    assert Annotation.from_dict(a.to_dict()) == a
    assert a.to_dict()["severity_override"] == "high"


def test_run_info_round_trips_through_dict():
    r = RunInfo(id="r1", state="running", mode="changed", base_ref="main", base_sha="a",
                head_sha="b", dirty=False, roots=[{"path": "."}],
                phases=[PhaseStatus(0, ".", "lizard", "ran", duration_s=1.5)])
    assert RunInfo.from_dict(r.to_dict()) == r


def test_phase_status_batches_round_trip():
    status = PhaseStatus(1, "", "stryker", "running", batches={"total": 3, "done": 1, "failed": 0})
    info = RunInfo("r", "running", "changed", "main", "b", "h", False, [], [status])
    assert RunInfo.from_dict(info.to_dict()).phases[0].batches == {"total": 3, "done": 1, "failed": 0}
    legacy = info.to_dict()
    del legacy["phases"][0]["batches"]
    assert RunInfo.from_dict(legacy).phases[0].batches is None
