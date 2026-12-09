from __future__ import annotations

from pathlib import Path

from codemate.config import Thresholds
from codemate.model import Scope, Severity
from codemate.phases.lizard_metrics import (
    FunctionMetrics,
    analyze_functions,
    lizard_findings,
)
from codemate.scope.git import ChangeSet


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")


def branchy(name: str, ccn: int) -> str:
    body = "".join(f"    if x == {i}:\n        return {i}\n" for i in range(ccn - 1))
    return f"def {name}(x):\n{body}    return -1\n"


def changes(mode: str, changed: dict[str, set[int]] | None = None) -> ChangeSet:
    changed = changed or {}
    return ChangeSet(mode, "main", "a", "b", False, sorted(changed), changed)  # type: ignore[arg-type]


def all_mode(files: list[str]) -> ChangeSet:
    return changes("all", {f: set() for f in files})


def test_ccn_over_10_is_medium_and_over_20_is_high(tmp_path):
    write(tmp_path, {"m.py": branchy("f", 11) + "\n" + branchy("g", 21)})
    p0, _ = lizard_findings(
        analyze_functions(tmp_path, ["m.py"]), all_mode(["m.py"]), Thresholds(), "python"
    )
    assert {(f.location.function, f.severity) for f in p0} == {
        ("f", Severity.MEDIUM),
        ("g", Severity.HIGH),
    }
    f = next(x for x in p0 if x.location.function == "f")
    assert f.rule == "CM-CPLX" and f.phase == 0 and f.language == "python"
    assert f.message == "CCN 11 > 10"
    assert f.title == "Cyclomatic complexity 11 in `f`"
    g = next(x for x in p0 if x.location.function == "g")
    assert g.message == "CCN 21 > 20"
    assert f.evidence.details == {"ccn": 11, "nloc": f.evidence.details["nloc"], "params": 1}
    assert f.evidence.tool == "lizard"


def test_ccn_at_threshold_is_not_reported(tmp_path):
    write(tmp_path, {"m.py": branchy("f", 10)})
    p0, _ = lizard_findings(
        analyze_functions(tmp_path, ["m.py"]), all_mode(["m.py"]), Thresholds(), "python"
    )
    assert p0 == []


def test_changed_mode_reports_only_functions_touching_changed_lines(tmp_path):
    src = branchy("f", 11) + branchy("g", 11)
    write(tmp_path, {"m.py": src, "renamed.py": branchy("h", 11)})
    metrics = analyze_functions(tmp_path, ["m.py", "renamed.py"])
    g = next(m for m in metrics["m.py"] if m.name == "g")
    f = next(m for m in metrics["m.py"] if m.name == "f")
    cs = changes("changed", {"m.py": {g.end_line}, "renamed.py": set()})
    p0, _ = lizard_findings(metrics, cs, Thresholds(), "python")
    assert [x.location.function for x in p0] == ["g"]
    assert p0[0].scope is Scope.CHANGED_LINES
    cs2 = changes("changed", {"m.py": {f.start_line}})
    p0, _ = lizard_findings(metrics, cs2, Thresholds(), "python")
    assert [x.location.function for x in p0] == ["f"]


def test_all_mode_reports_unchanged_functions_with_scope(tmp_path):
    write(tmp_path, {"m.py": branchy("f", 11)})
    p0, _ = lizard_findings(
        analyze_functions(tmp_path, ["m.py"]), changes("all"), Thresholds(), "python"
    )
    assert [x.scope for x in p0] == [Scope.UNCHANGED]


def test_long_function_and_many_params_are_low_phase_3(tmp_path):
    body = "".join(f"    x{i} = {i}\n" for i in range(55))
    write(tmp_path, {"m.py": f"def long_one():\n{body}\ndef many(a, b, c, d, e, f):\n    return a\n"})
    p0, p3 = lizard_findings(
        analyze_functions(tmp_path, ["m.py"]), all_mode(["m.py"]), Thresholds(), "python"
    )
    assert p0 == []
    by_rule = {f.rule: f for f in p3}
    assert set(by_rule) == {"CM-LONG", "CM-PARAMS"}
    assert all(f.phase == 3 and f.severity is Severity.LOW for f in p3)
    assert by_rule["CM-LONG"].message == "56 NLOC > 50"
    assert by_rule["CM-LONG"].title == "Long function `long_one` (56 NLOC)"
    assert by_rule["CM-LONG"].location.function == "long_one"
    assert by_rule["CM-PARAMS"].message == "6 parameters > 5"
    assert by_rule["CM-PARAMS"].title == "Too many parameters in `many` (6)"


def test_typescript_and_tsx_are_analyzed(tmp_path):
    ts = "function f(a: number) {\n" + "".join(f"  if (a === {i}) {{ return {i}; }}\n" for i in range(11)) + "  return 0;\n}\n"
    tsx = "export function C(p: {a: number}) {\n" + "".join(f"  if (p.a === {i}) {{ return <b>{i}</b>; }}\n" for i in range(11)) + "  return <i/>;\n}\n"
    write(tmp_path, {"a.ts": ts, "b.tsx": tsx})
    metrics = analyze_functions(tmp_path, ["a.ts", "b.tsx"])
    assert [m.name for m in metrics["a.ts"]] == ["f"]
    assert [m.name for m in metrics["b.tsx"]] == ["C"]
    p0, _ = lizard_findings(metrics, all_mode(["a.ts", "b.tsx"]), Thresholds(), "typescript")
    assert {x.location.file for x in p0} == {"a.ts", "b.tsx"}


def test_function_metrics_is_frozen():
    m = FunctionMetrics("f", 1, 2, 1, 1, 0)
    try:
        m.ccn = 5  # type: ignore[misc]
    except AttributeError:
        return
    raise AssertionError("expected frozen")


def test_run_lizard_returns_two_ran_outcomes_and_names_failed_files(tmp_path, monkeypatch):
    import importlib.metadata

    import lizard

    from codemate.config import Config
    from codemate.phases.lizard_metrics import run_lizard
    from codemate.scope.roots import ProjectRoot, RootFiles

    write(tmp_path, {"m.py": branchy("f", 11), "bad.py": "x = 1\n"})
    real = lizard.analyze_file

    def flaky(path):
        if str(path).endswith("bad.py"):
            raise RuntimeError("boom")
        return real(path)

    monkeypatch.setattr(lizard, "analyze_file", flaky)
    ctx = type("Ctx", (), {})()
    ctx.repo, ctx.config, ctx.changes = tmp_path, Config(), all_mode(["m.py", "bad.py"])
    rf = RootFiles(ProjectRoot("", "python", "pytest"), ["m.py", "bad.py"])
    p0, p3 = run_lizard(ctx, rf)
    assert (p0.status.phase, p3.status.phase) == (0, 3)
    for o in (p0, p3):
        assert o.status.status == "ran" and o.status.tool == "lizard"
        assert o.status.tool_version == importlib.metadata.version("lizard")
        assert o.status.reason == "lizard failed on: bad.py"
    assert [f.rule for f in p0.findings] == ["CM-CPLX"] and p3.findings == []
