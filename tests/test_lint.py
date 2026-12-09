from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from codemate.config import Config, TestOverride
from codemate.exec import CompletedCommand, SubprocessExecutor
from codemate.model import Scope, Severity, finding_id
from codemate.phases.base import PhaseContext
from codemate.phases.lint import (
    has_eslint_config,
    has_ruff_config,
    parse_eslint,
    parse_ruff,
    run_lint,
)
from codemate.scope.git import ChangeSet
from codemate.scope.roots import ProjectRoot, RootFiles
from codemate.store import RunHandle
from tests.helpers import FakeExecutor, make_fixture_repo

DATA = Path(__file__).parent / "data"
ESLINT = json.loads(DATA.joinpath("eslint.json").read_text(encoding="utf-8"))
RUFF = json.loads(DATA.joinpath("ruff.json").read_text(encoding="utf-8"))
TS_ROOT = RootFiles(ProjectRoot("", "typescript", "vitest"), ["src/billing.ts", "src/report.ts"])
PY_ROOT = RootFiles(ProjectRoot("", "python", "pytest"), ["billing/rules.py", "billing/report.py"])
# Recorded: no-unused-vars at src/billing.ts:56:9 (ESLint), F401 at billing/rules.py:2:8 (ruff).


def _changes(mode: str, changed: dict[str, set[int]] | None = None) -> ChangeSet:
    changed = changed or {}
    return ChangeSet(mode, "main", "b", "h", False, sorted(changed), changed)  # type: ignore[arg-type]


def _ctx(repo: Path, executor, changes: ChangeSet, config: Config | None = None) -> PhaseContext:
    run_dir = repo / ".codemate" / "runs" / "r1"
    run_dir.mkdir(parents=True, exist_ok=True)
    return PhaseContext(repo, RunHandle(run_dir), config or Config(), changes, executor, 2)


def _done(stdout: str = "[]", returncode: int = 0, stderr: str = ""):
    return lambda cmd, cwd: CompletedCommand(returncode, stdout, stderr, 0.1)


def _eslint_rule(handler):
    return (lambda cmd: "eslint" in cmd, handler)


def _ruff_rule(handler):
    return (lambda cmd: "ruff" in cmd, handler)


def _ts_repo(tmp_path: Path) -> Path:
    (tmp_path / "eslint.config.mjs").write_text("export default [];\n", encoding="utf-8")
    return tmp_path


def _py_repo(tmp_path: Path) -> Path:
    (tmp_path / "ruff.toml").write_text("", encoding="utf-8")
    return tmp_path


# -- parsing ----------------------------------------------------------------


def test_parse_eslint_maps_severity_and_relativizes_windows_paths(tmp_path):
    items = [{"filePath": f"{tmp_path}\\src\\a.ts", "messages": [
        {"ruleId": "no-unused-vars", "severity": 2, "message": "x is unused", "line": 3, "endLine": 3, "column": 7}]}]
    (issue,) = parse_eslint(items, tmp_path)
    assert issue.location.file == "src/a.ts" and issue.severity is Severity.MEDIUM and issue.rule == "no-unused-vars"


def test_parse_eslint_warning_is_low_and_missing_rule_or_endline_are_tolerated(tmp_path):
    items = [{"filePath": str(tmp_path / "a.ts"), "messages": [
        {"ruleId": None, "severity": 1, "message": "Parsing error", "line": 4, "column": 2}]}]
    (issue,) = parse_eslint(items, tmp_path)
    assert issue.severity is Severity.LOW and issue.rule == "unknown"
    assert (issue.location.start_line, issue.location.end_line) == (4, 4)


@pytest.mark.parametrize(
    "text",
    [
        "File ignored because of a matching ignore pattern. Use \"--no-ignore\" to disable file ignore settings.",
        "File ignored because no matching configuration was supplied.",
    ],
)
def test_parse_eslint_drops_file_ignored_notices(tmp_path, text):
    real = {"ruleId": "r", "severity": 1, "message": "real", "line": 2, "column": 1}
    items = [{"filePath": str(tmp_path / "dist" / "a.js"), "messages": [
        {"ruleId": None, "severity": 1, "message": text}, real]}]
    (issue,) = parse_eslint(items, tmp_path)
    assert issue.rule == "r"


def test_parse_eslint_resolves_relative_paths_against_cwd_and_drops_outside_repo(tmp_path):
    message = {"ruleId": "r", "severity": 2, "message": "m", "line": 1, "column": 1}
    items = [
        {"filePath": "src/a.ts", "messages": [message]},
        {"filePath": "../../elsewhere/b.ts", "messages": [message]},
    ]
    (issue,) = parse_eslint(items, tmp_path, tmp_path / "pkg")
    assert issue.location.file == "pkg/src/a.ts"


def test_parse_recorded_eslint_finds_seeded_unused_variable(tmp_path):
    (issue,) = parse_eslint(ESLINT, tmp_path)
    assert issue.location.file == "src/billing.ts" and issue.location.start_line == 56
    assert issue.rule == "@typescript-eslint/no-unused-vars" and issue.tool == "eslint"
    assert issue.severity is Severity.MEDIUM and issue.column == 9


def test_parse_recorded_ruff_finds_seeded_unused_import(tmp_path):
    (issue,) = parse_ruff(RUFF, tmp_path)
    assert issue.location.file == "billing/rules.py" and issue.location.start_line == 2
    assert issue.rule == "F401" and issue.tool == "ruff" and issue.severity is Severity.MEDIUM
    assert "imported but unused" in issue.message and issue.column == 8


def test_parse_ruff_syntax_error_has_no_code(tmp_path):
    items = [{"code": None, "message": "SyntaxError: x", "filename": str(tmp_path / "a.py"),
              "location": {"row": 3, "column": 1}, "end_location": {"row": 3, "column": 5}}]
    (issue,) = parse_ruff(items, tmp_path)
    assert issue.rule == "syntax-error" and issue.location.file == "a.py"


# -- config detection -------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["eslint.config.js", "eslint.config.mjs", "eslint.config.cts", ".eslintrc", ".eslintrc.json", ".eslintrc.yaml"]
)
def test_has_eslint_config_finds_config_files(tmp_path, name):
    assert not has_eslint_config(tmp_path)
    (tmp_path / name).write_text("", encoding="utf-8")
    assert has_eslint_config(tmp_path)


def test_has_eslint_config_reads_package_json_key(tmp_path):
    (tmp_path / "package.json").write_text('{"name": "x"}', encoding="utf-8")
    assert not has_eslint_config(tmp_path)
    (tmp_path / "package.json").write_text('{"eslintConfig": {"rules": {}}}', encoding="utf-8")
    assert has_eslint_config(tmp_path)


@pytest.mark.parametrize("name", ["ruff.toml", ".ruff.toml"])
def test_has_ruff_config_finds_config_files(tmp_path, name):
    assert not has_ruff_config(tmp_path)
    (tmp_path / name).write_text("", encoding="utf-8")
    assert has_ruff_config(tmp_path)


def test_has_ruff_config_reads_pyproject_table(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
    assert not has_ruff_config(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[tool.ruff.lint]\nselect = ['F']\n", encoding="utf-8")
    assert has_ruff_config(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
    assert has_ruff_config(tmp_path)


def test_has_ruff_config_tolerates_broken_pyproject(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[[[", encoding="utf-8")
    assert not has_ruff_config(tmp_path)


# -- the phase --------------------------------------------------------------


@pytest.mark.parametrize(("rf", "tool"), [(TS_ROOT, "eslint"), (PY_ROOT, "ruff")])
def test_no_config_skips_with_reason(tmp_path, rf, tool):
    fake = FakeExecutor()
    out = run_lint(_ctx(tmp_path, fake, _changes("all")), rf)
    assert (out.status.phase, out.status.tool, out.status.status) == (4, tool, "skipped")
    assert out.status.root == "" and out.status.reason == f"no {'ESLint' if tool == 'eslint' else 'ruff'} config in ."
    assert out.findings == [] and fake.calls == []


def test_no_config_reason_names_the_root_path(tmp_path):
    rf = RootFiles(ProjectRoot("web", "typescript", "vitest"), ["a.ts"])
    out = run_lint(_ctx(tmp_path, FakeExecutor(), _changes("all")), rf)
    assert out.status.reason == "no ESLint config in web or above it"


@pytest.mark.parametrize(
    ("rf", "config", "rule"),
    [
        (RootFiles(ProjectRoot("packages/a", "typescript", "vitest"), ["packages/a/src/x.ts"]),
         "eslint.config.mjs", "eslint"),
        (RootFiles(ProjectRoot("packages/b", "python", "pytest"), ["packages/b/x.py"]),
         "ruff.toml", "ruff"),
    ],
)
def test_config_at_the_repo_top_covers_a_nested_root(tmp_path, rf, config, rule):
    (tmp_path / config).write_text("", encoding="utf-8")
    fake = FakeExecutor([((lambda cmd: rule in cmd), _done())])
    out = run_lint(_ctx(tmp_path, fake, _changes("all")), rf)
    assert out.status.status == "ran" and len(fake.calls) == 1


def test_config_lookup_stops_at_the_repo_top(tmp_path):
    (tmp_path / "eslint.config.mjs").write_text("", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    fake = FakeExecutor([_eslint_rule(_done())])
    out = run_lint(_ctx(repo, fake, _changes("all")), TS_ROOT)
    assert out.status.status == "skipped" and fake.calls == []


_LONG = "src/" + "deeply_nested_directory_name/" * 3


def _first_file_issue(cmd, cwd):
    """A fake ESLint run: one issue on the first file it was given, to tell the chunks apart."""
    first = cmd[cmd.index("json") + 1]
    item = {"filePath": first, "messages": [{"ruleId": "r", "severity": 2, "message": "m", "line": 1}]}
    return CompletedCommand(1, json.dumps([item]), "", 0.1)


def test_long_file_lists_are_split_across_commands_and_merged(tmp_path):
    repo = _ts_repo(tmp_path)
    files = [f"{_LONG}module_{i:03d}.ts" for i in range(300)]
    fake = FakeExecutor([_eslint_rule(_first_file_issue)])
    out = run_lint(_ctx(repo, fake, _changes("all")), RootFiles(TS_ROOT.root, files))
    assert out.status.status == "ran"
    assert len(fake.calls) > 1
    assert all(len(" ".join(f'"{a}"' for a in cmd)) < 7000 for cmd in fake.calls)
    assert [f for cmd in fake.calls for f in cmd[cmd.index("json") + 1:]] == files
    assert [f.location.file for f in out.findings] == [cmd[cmd.index("json") + 1] for cmd in fake.calls]


def test_a_failing_chunk_fails_the_phase_with_its_reason(tmp_path):
    repo = _ts_repo(tmp_path)
    files = [f"{_LONG}module_{i:03d}.ts" for i in range(300)]
    answers = iter([_done("[]", 0), _done("", 2, "chunk two broke\n")])
    fake = FakeExecutor([_eslint_rule(lambda cmd, cwd: next(answers)(cmd, cwd))])
    out = run_lint(_ctx(repo, fake, _changes("all")), RootFiles(TS_ROOT.root, files))
    assert out.status.status == "failed" and out.status.reason == "eslint failed: chunk two broke"
    assert len(fake.calls) == 2 and out.findings == []


def test_ruff_chunks_reuse_the_command_that_was_found_installed(tmp_path):
    repo = _py_repo(tmp_path)
    files = [f"{_LONG}module_{i:03d}.py" for i in range(300)]
    fake = FakeExecutor([
        (lambda cmd: "-m" in cmd, _done("", 1, "No module named ruff\n")),
        (lambda cmd: cmd[0] == "ruff", _done()),
    ])
    out = run_lint(_ctx(repo, fake, _changes("all")), RootFiles(PY_ROOT.root, files))
    assert out.status.status == "ran"
    assert "-m" in fake.calls[0] and len(fake.calls) > 2
    assert all(cmd[0] == "ruff" for cmd in fake.calls[1:])
    assert [f for cmd in fake.calls[1:] for f in cmd[cmd.index("--exit-zero") + 1:]] == files


def test_eslint_all_mode_reports_every_issue(tmp_path):
    repo = _ts_repo(tmp_path)
    fake = FakeExecutor([_eslint_rule(_done(json.dumps(ESLINT), returncode=1))])
    out = run_lint(_ctx(repo, fake, _changes("all")), TS_ROOT)
    assert out.status.status == "ran" and out.status.tool == "eslint" and out.status.phase == 4
    (f,) = out.findings
    assert f.rule == "CM-LINT" and f.phase == 4 and f.severity is Severity.MEDIUM
    assert f.language == "typescript" and f.origin == "tool"
    assert (f.location.file, f.location.start_line, f.location.end_line) == ("src/billing.ts", 56, 56)
    assert f.title == f"eslint @typescript-eslint/no-unused-vars: {ESLINT[0]['messages'][0]['message']}"
    assert f.id == finding_id("CM-LINT", "src/billing.ts", 56, "@typescript-eslint/no-unused-vars:9")
    assert f.evidence.tool == "eslint" and f.scope is Scope.UNCHANGED


def test_eslint_command_runs_in_root_dir_on_root_relative_files(tmp_path):
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "eslint.config.mjs").write_text("", encoding="utf-8")
    seen: list[Path] = []

    def handler(cmd, cwd):
        seen.append(cwd)
        return CompletedCommand(0, "[]", "", 0.1)

    fake = FakeExecutor([_eslint_rule(handler)])
    rf = RootFiles(ProjectRoot("web", "typescript", "vitest"), ["web/src/a.ts", "web/src/b.ts"])
    out = run_lint(_ctx(tmp_path, fake, _changes("all")), rf)
    assert out.status.status == "ran"
    assert fake.calls == [["npx", "--no", "--", "eslint", "--format", "json", "src/a.ts", "src/b.ts"]]
    assert seen == [tmp_path / "web"]


def test_ruff_all_mode_reports_every_issue(tmp_path):
    repo = _py_repo(tmp_path)
    fake = FakeExecutor([_ruff_rule(_done(json.dumps(RUFF)))])
    out = run_lint(_ctx(repo, fake, _changes("all")), PY_ROOT)
    assert out.status.status == "ran" and out.status.tool == "ruff"
    (f,) = out.findings
    assert f.language == "python" and f.title.startswith("ruff F401: ")
    assert f.id == finding_id("CM-LINT", "billing/rules.py", 2, "F401:8")
    assert fake.calls == [["python", "-m", "ruff", "check", "--output-format", "json", "--exit-zero",
                           "billing/rules.py", "billing/report.py"]]


def test_ruff_uses_override_python(tmp_path):
    repo = _py_repo(tmp_path)
    fake = FakeExecutor([_ruff_rule(_done())])
    config = Config(tests={"": TestOverride(python="/opt/py/bin/python")})
    run_lint(_ctx(repo, fake, _changes("all"), config), PY_ROOT)
    assert fake.calls[0][:3] == ["/opt/py/bin/python", "-m", "ruff"]


def test_ruff_falls_back_to_ruff_binary_when_module_missing(tmp_path):
    repo = _py_repo(tmp_path)

    def module(cmd, cwd):
        return CompletedCommand(1, "", "/usr/bin/python: No module named ruff\n", 0.0)

    fake = FakeExecutor([
        (lambda cmd: "-m" in cmd, module),
        (lambda cmd: cmd[0] == "ruff", _done(json.dumps(RUFF))),
    ])
    out = run_lint(_ctx(repo, fake, _changes("all")), PY_ROOT)
    assert out.status.status == "ran" and len(out.findings) == 1
    assert fake.calls[1][:2] == ["ruff", "check"] and "-m" not in fake.calls[1]


def test_ruff_missing_everywhere_skips(tmp_path):
    repo = _py_repo(tmp_path)
    out = run_lint(_ctx(repo, FakeExecutor(), _changes("all")), PY_ROOT)
    assert out.status.status == "skipped" and out.status.reason == "ruff not installed in ."


@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [
        (127, "executable not found: npx"),
        (1, "npm error npx canceled due to missing packages and no YES option: [eslint@9]"),
        (1, "npm error could not determine executable to run"),
    ],
)
def test_eslint_not_installed_skips(tmp_path, returncode, stderr):
    repo = _ts_repo(tmp_path)
    fake = FakeExecutor([_eslint_rule(_done("", returncode, stderr))])
    out = run_lint(_ctx(repo, fake, _changes("all")), TS_ROOT)
    assert out.status.status == "skipped" and out.status.reason == "eslint not installed in ."


def test_eslint_exit_one_with_findings_is_a_normal_run(tmp_path):
    repo = _ts_repo(tmp_path)
    fake = FakeExecutor([_eslint_rule(_done(json.dumps(ESLINT), 1))])
    assert run_lint(_ctx(repo, fake, _changes("all")), TS_ROOT).status.status == "ran"


def test_eslint_exit_two_fails_with_first_stderr_line(tmp_path):
    repo = _ts_repo(tmp_path)
    fake = FakeExecutor([_eslint_rule(_done("", 2, "\nOops! Something went wrong!\nmore\n"))])
    out = run_lint(_ctx(repo, fake, _changes("all")), TS_ROOT)
    assert out.status.status == "failed" and "Oops! Something went wrong!" in out.status.reason
    assert out.findings == []


def test_unparseable_json_fails(tmp_path):
    repo = _py_repo(tmp_path)
    fake = FakeExecutor([_ruff_rule(_done("not json", 0, "warning: something\n"))])
    out = run_lint(_ctx(repo, fake, _changes("all")), PY_ROOT)
    assert out.status.status == "failed" and "warning: something" in out.status.reason


def test_ruff_nonzero_exit_fails(tmp_path):
    repo = _py_repo(tmp_path)
    fake = FakeExecutor([_ruff_rule(_done("", 2, "error: invalid config\n"))])
    out = run_lint(_ctx(repo, fake, _changes("all")), PY_ROOT)
    assert out.status.status == "failed" and "invalid config" in out.status.reason


def test_changed_mode_keeps_only_changed_lines(tmp_path):
    repo = _py_repo(tmp_path)
    second = {**RUFF[0], "location": {"row": 9, "column": 1}, "end_location": {"row": 9, "column": 4}, "code": "F841"}
    payload = json.dumps([RUFF[0], second])

    def run(changed):
        fake = FakeExecutor([_ruff_rule(_done(payload))])
        return run_lint(_ctx(repo, fake, _changes("changed", changed)), PY_ROOT).findings

    (f,) = run({"billing/rules.py": {2, 3}})
    assert f.location.start_line == 2 and f.scope is Scope.CHANGED_LINES
    assert run({"billing/rules.py": {20}}) == []  # same file, other lines
    assert run({}) == []
    assert len(run({"billing/rules.py": {2, 9}})) == 2


# -- real tools -------------------------------------------------------------


@pytest.mark.slow
def test_real_ruff_on_py_fixture(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    config = Config(tests={"": TestOverride(python=sys.executable)})  # the venv that has ruff
    out = run_lint(_ctx(repo, SubprocessExecutor(), _changes("all"), config), PY_ROOT)
    assert out.status.status == "ran", out.status
    assert [(f.location.file, f.location.start_line, f.title.split(":")[0]) for f in out.findings] == [
        ("billing/rules.py", 2, "ruff F401")
    ]


@pytest.mark.slow
def test_real_eslint_on_ts_fixture(tmp_path):
    if shutil.which("npx") is None:
        pytest.skip("Node.js (npx) not available")
    repo = make_fixture_repo("ts-vitest", tmp_path)
    # node_modules lands in the scratch repo, never under tests/fixtures/.
    install = subprocess.run(
        ["npm", "ci", "--no-audit", "--no-fund"], check=False, cwd=repo, capture_output=True, text=True, shell=True
    )
    if install.returncode != 0:
        pytest.skip(f"npm ci failed: {install.stderr.strip()[:200]}")
    out = run_lint(_ctx(repo, SubprocessExecutor(), _changes("all")), TS_ROOT)
    assert out.status.status == "ran", out.status
    (f,) = out.findings
    assert f.location.file == "src/billing.ts" and "no-unused-vars" in f.title


@pytest.mark.slow
def test_real_eslint_missing_is_skipped_not_installed(tmp_path):
    if shutil.which("npx") is None:
        pytest.skip("Node.js (npx) not available")
    repo = make_fixture_repo("ts-vitest", tmp_path)  # config present, node_modules absent
    out = run_lint(_ctx(repo, SubprocessExecutor(), _changes("all")), TS_ROOT)
    assert out.status.status == "skipped", out.status
    assert out.status.reason == "eslint not installed in ."
