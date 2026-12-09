from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from codemate.adapters import ADAPTERS
from codemate.adapters.mutation import (
    Batch,
    LineRange,
    MutantStatus,
    MutatorTool,
    MutatorUnavailable,
)
from codemate.adapters.stryker import (
    STRYKER_VERSION,
    StrykerMutator,
    batch_config,
    parse_report,
    sandbox_dir,
    stryker_error,
)
from codemate.config import load_config
from codemate.exec import CompletedCommand, SubprocessExecutor
from codemate.phases.base import PhaseContext
from codemate.scope.git import ChangeSet, collect_changes
from codemate.scope.roots import ProjectRoot
from tests.helpers import (
    FakeExecutor,
    git,
    make_fixture_repo,
    new_run_in,
    npm_ci_or_skip,
)

DATA = Path(__file__).parent / "data"
ROOT = ProjectRoot("", "typescript", "vitest")
NODE_ARGV = ["node", "--version"]
NPM_ARGV = [
    "npm", "install", "--no-audit", "--no-fund", "--omit=peer", "--legacy-peer-deps", "--ignore-scripts",
    "@stryker-mutator/core@10.1.1", "@stryker-mutator/vitest-runner@10.1.1",
]
HOISTED = "this root's dependencies are hoisted to the repo top; Stryker's sandbox can't resolve them yet"
ERROR_LINE = "\x1b[31m12:00:01 (4242) ERROR DryRunExecutor One or more tests failed in the initial test run\x1b[39m"
TOOL = MutatorTool(("node", "/tools/stryker.js"), "10.1.1", "codemate")


def _package(base: Path, name: str, version: str) -> None:
    path = base / "node_modules" / name / "package.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": name, "version": version}), encoding="utf-8")


def _repo(tmp_path: Path, vitest: bool = True) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    if vitest:
        _package(repo, "vitest", "5.1.2")
    return repo


def _npm_install(cmd) -> bool:
    return cmd[:2] == ["npm", "install"]


def _node_version(cmd) -> bool:
    return cmd == NODE_ARGV


def _setup_executor(*rules, node: str = "v22.12.0") -> FakeExecutor:
    """A ``FakeExecutor`` for ``setup``: ``node --version`` prints ``node``, then ``rules`` answer."""
    return FakeExecutor([(_node_version, lambda cmd, cwd: CompletedCommand(0, f"{node}\n", "", 0.1)), *rules])


def _npm_calls(fake: FakeExecutor) -> list:
    return [c for c in fake.calls if _npm_install(c)]


def _install_ok(cmd, cwd):
    _package(cwd, "@stryker-mutator/core", STRYKER_VERSION)
    _package(cwd, "@stryker-mutator/vitest-runner", STRYKER_VERSION)
    return CompletedCommand(0, "added 186 packages in 11s\n", "", 11.0)


def _tools(repo: Path) -> Path:
    return repo / ".codemate" / "tools"


def _ctx(repo: Path, executor) -> PhaseContext:
    changes = ChangeSet("changed", "main", "b", "h", False, [], {})
    return PhaseContext(repo, new_run_in(repo), load_config(repo, {}, {}), changes, executor, 1)


def _stryker(cmd) -> bool:
    return cmd[0] == "node"


def _config_of(cmd) -> dict:
    return json.loads(Path(cmd[-1]).read_text(encoding="utf-8"))


def _node_22_or_skip() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    version = subprocess.run([node, "--version"], check=False, capture_output=True, text=True).stdout.strip()
    major = re.match(r"v(\d+)\.", version)
    if major is None or int(major.group(1)) < 22:
        pytest.skip(f"Stryker 10 needs Node >= 22; node --version printed {version!r}")


@pytest.mark.slow
def test_stryker_runs_one_batch_on_the_fixture(tmp_path):
    _node_22_or_skip()
    repo = make_fixture_repo("ts-vitest", tmp_path)
    npm_ci_or_skip(repo)
    ctx = PhaseContext(repo, new_run_in(repo), load_config(repo, {}, {}),
                       collect_changes(repo, "main", False), SubprocessExecutor(), 2)
    root, mutator = ProjectRoot("", "typescript", "vitest"), StrykerMutator()
    tool = mutator.setup(repo, root, ctx.executor)
    batch = Batch(1, (LineRange("src/billing.ts", 11, 16),), ("test/billing.test.ts",))
    result = mutator.run_batch(ctx, root, tool, batch, 2, 1)
    assert result.error is None, (ctx.run.dir / "raw/mutation/root-typescript/batch-1.log").read_text()
    survivor = next(m for m in result.mutants if m.status is MutantStatus.SURVIVED and m.start_line == 14)
    assert survivor.original == 'kind === "wholesale" && total > 1000'
    ignored = git(repo, "status", "--porcelain", "--ignored").splitlines()
    assert set(ignored) == {"!! .codemate/", "!! node_modules/"}
    assert not sandbox_dir(repo, ctx.run.dir.name, "root-typescript", 1).exists()


def test_parse_report_maps_status_text_and_tests(tmp_path):
    data = json.loads((DATA / "stryker-report.json").read_text(encoding="utf-8"))
    mutants = parse_report(data, tmp_path, tmp_path)
    assert {m.file for m in mutants} == {"src/billing.ts"}
    s = next(m for m in mutants if m.status is MutantStatus.SURVIVED and m.mutator == "LogicalOperator")
    assert (s.start_line, s.original, s.replacement) == (14, 'kind === "wholesale" && total > 1000', 'kind === "wholesale" || total > 1000')
    assert s.covered_by == ("billing > classifies retail and wholesale",)
    assert any(m.status is MutantStatus.NO_COVERAGE and m.end_line > m.start_line for m in mutants)
    assert any(m.status is MutantStatus.KILLED for m in mutants)


def test_parse_report_prefixes_the_root_path(tmp_path):
    data = json.loads((DATA / "stryker-report.json").read_text(encoding="utf-8"))
    assert {m.file for m in parse_report(data, tmp_path, tmp_path / "apps" / "web")} == {"apps/web/src/billing.ts"}


def test_parse_report_sorts_and_reads_multi_line_originals(tmp_path):
    data = json.loads((DATA / "stryker-report.json").read_text(encoding="utf-8"))
    mutants = parse_report(data, tmp_path, tmp_path)
    assert mutants == sorted(mutants, key=lambda m: (m.file, m.start_line, m.start_col, m.id))
    block = next(m for m in mutants if m.mutator == "BlockStatement" and m.status is MutantStatus.NO_COVERAGE)
    assert (block.original, block.covered_by) == ('{\n    return "trade";\n  }', ())
    killed = next(m for m in mutants if m.status is MutantStatus.KILLED)
    assert killed.killed_by == ("billing > classifies retail and wholesale",)


def _report(source: str, mutant: dict, key: str = "src/a.ts") -> dict:
    tests = {"test/a.test.ts": {"tests": [{"id": "0", "name": "a > works"}]}}
    return {"files": {key: {"language": "typescript", "source": source, "mutants": [mutant]}}, "testFiles": tests}


def test_parse_report_reads_javascript_columns_and_keeps_unknown_test_ids(tmp_path):
    # Line 2 holds an astral character: JavaScript counts it as two columns. Lines end in CRLF.
    source = 'const x = 1;\r\na("\U0001F600", b && c);\r\n'
    mutant = {"id": "1", "mutatorName": "LogicalOperator", "replacement": "b || c", "status": "Timeout",
              "coveredBy": ["0", "7"], "location": {"start": {"line": 2, "column": 9}, "end": {"line": 2, "column": 15}}}
    [m] = parse_report(_report(source, mutant), tmp_path, tmp_path)
    assert (m.original, m.status, m.covered_by, m.killed_by) == ("b && c", MutantStatus.TIMEOUT, ("a > works", "7"), ())


def test_parse_report_flags_string_literal_mutants(tmp_path):
    data = json.loads((DATA / "stryker-report.json").read_text(encoding="utf-8"))
    mutants = parse_report(data, tmp_path, tmp_path)
    assert {m.mutator for m in mutants if m.string_literal} == {"StringLiteral"}
    assert any(not m.string_literal for m in mutants)


def test_parse_report_drops_files_outside_the_repo(tmp_path):
    mutant = {"id": "1", "mutatorName": "StringLiteral", "replacement": '""', "status": "Survived",
              "location": {"start": {"line": 1, "column": 1}, "end": {"line": 1, "column": 4}}}
    assert parse_report(_report('"a"\n', mutant, "../outside/a.ts"), tmp_path / "repo", tmp_path / "repo") == []


@pytest.mark.parametrize(("raw", "status"), [
    ("Killed", MutantStatus.KILLED), ("Survived", MutantStatus.SURVIVED),
    ("NoCoverage", MutantStatus.NO_COVERAGE), ("Timeout", MutantStatus.TIMEOUT),
    ("CompileError", MutantStatus.ERROR), ("RuntimeError", MutantStatus.ERROR),
    ("Ignored", MutantStatus.IGNORED), ("Pending", MutantStatus.IGNORED),
])
def test_parse_report_status_map(tmp_path, raw, status):
    mutant = {"id": "1", "mutatorName": "StringLiteral", "replacement": '""', "status": raw,
              "location": {"start": {"line": 1, "column": 1}, "end": {"line": 1, "column": 4}}}
    [m] = parse_report(_report('"a"\n', mutant), tmp_path, tmp_path)
    assert m.status is status


def test_batch_config_is_exact(tmp_path):
    batch = Batch(4, (LineRange("apps/web/src/a.ts", 3, 5),), ("apps/web/test/a.test.ts",))
    sandbox, report = tmp_path / "sandbox" / "batch-4", tmp_path / "raw" / "batch-4.json"
    assert batch_config("apps/web", batch, "vitest", 3, sandbox, report) == {
        "testRunner": "vitest",
        "plugins": ["@stryker-mutator/vitest-runner"],
        "coverageAnalysis": "perTest",
        "concurrency": 3,
        "mutate": ["src/a.ts:3-5"],
        "testFiles": ["test/a.test.ts"],
        "tempDirName": sandbox.as_posix(),
        "cleanTempDir": "always",
        "ignorePatterns": ["/.codemate", "/.git"],
        "reporters": ["json"],
        "jsonReporter": {"fileName": report.as_posix()},
        "allowEmpty": True,
        "incremental": False,
        "logLevel": "info",
        "fileLogLevel": "off",
    }


def test_batch_config_for_the_repo_top_root(tmp_path):
    batch = Batch(1, (LineRange("src/a.ts", 3, 5), LineRange("src/b.ts", 1, 1)), ("test/a.test.ts",))
    config = batch_config("", batch, "jest", 1, tmp_path / "s", tmp_path / "r.json")
    assert (config["mutate"], config["testFiles"], config["plugins"]) == (
        ["src/a.ts:3-5", "src/b.ts:1-1"], ["test/a.test.ts"], ["@stryker-mutator/jest-runner"],
    )


def test_batch_config_escapes_glob_characters_in_paths(tmp_path):
    # Stryker matches `mutate` and `testFiles` as minimatch globs: each path must match only itself.
    batch = Batch(1, (
        LineRange("apps/web/src/app/[id]/page.tsx", 3, 5),
        LineRange("apps/web/src/{x}.ts", 1, 2),
        LineRange("apps/web/src/(group)/a*b?.ts", 7, 7),
        LineRange("apps/web/!lead/x.ts", 1, 1),
    ), ("apps/web/src/app/[id]/page.test.tsx", "apps/web/test/{x}.test.ts"))
    config = batch_config("apps/web", batch, "vitest", 1, tmp_path / "s", tmp_path / "r.json")
    assert config["mutate"] == [
        "src/app/[[]id[]]/page.tsx:3-5",
        "src/[{]x[}].ts:1-2",
        "src/[(]group[)]/a[*]b[?].ts:7-7",
        "./!lead/x.ts:1-1",
    ]
    assert config["testFiles"] == ["src/app/[[]id[]]/page.test.tsx", "test/[{]x[}].test.ts"]


def test_batch_config_turns_commas_into_one_character_wildcards_when_a_path_has_a_brace(tmp_path):
    # Brace expansion splits "{a,b}" before any glob escape is read: "?" keeps it one pattern.
    batch = Batch(1, (LineRange("src/{a,b}/c.ts", 1, 1), LineRange("src/a,b.ts", 2, 2)), ("test/{a,b}.test.ts",))
    config = batch_config("", batch, "jest", 1, tmp_path / "s", tmp_path / "r.json")
    assert config["mutate"] == ["src/[{]a?b[}]/c.ts:1-1", "src/a,b.ts:2-2"]
    assert config["testFiles"] == ["test/[{]a?b[}].test.ts"]


def test_setup_prefers_the_targets_stryker_10(tmp_path):
    repo = _repo(tmp_path)
    _package(repo, "@stryker-mutator/core", "10.0.2")
    _package(repo, "@stryker-mutator/vitest-runner", "10.0.2")
    _package(repo / "apps" / "web", "vitest", "5.1.2")
    fake = _setup_executor((_npm_install, _install_ok))
    tool = StrykerMutator().setup(repo, ProjectRoot("apps/web", "typescript", "vitest"), fake)
    core = repo / "node_modules" / "@stryker-mutator" / "core"
    assert tool == MutatorTool(("node", str(core / "bin" / "stryker.js")), "10.0.2", "target")
    assert fake.calls == [NODE_ARGV]


def test_setup_ignores_a_targets_stryker_9(tmp_path):
    repo = _repo(tmp_path)
    _package(repo, "@stryker-mutator/core", "9.6.1")
    _package(repo, "@stryker-mutator/vitest-runner", "9.6.1")
    fake = _setup_executor((_npm_install, _install_ok))
    tool = StrykerMutator().setup(repo, ROOT, fake)
    assert (tool.source, tool.version, fake.calls) == ("codemate", "10.1.1", [NODE_ARGV, NPM_ARGV])


def test_setup_ignores_a_targets_stryker_10_without_the_runner_plugin(tmp_path):
    repo = _repo(tmp_path)
    _package(repo, "@stryker-mutator/core", "10.0.2")
    _package(repo, "@stryker-mutator/jest-runner", "10.0.2")
    fake = _setup_executor((_npm_install, _install_ok))
    assert StrykerMutator().setup(repo, ROOT, fake).source == "codemate"


def test_setup_installs_into_codemate_tools(tmp_path):
    repo = _repo(tmp_path)
    seen = []

    def install(cmd, cwd):
        seen.append((cwd.name, json.loads((cwd / "package.json").read_text(encoding="utf-8"))))
        return _install_ok(cmd, cwd)

    fake = _setup_executor((_npm_install, install))
    tool = StrykerMutator().setup(repo, ROOT, fake)
    final = _tools(repo) / "stryker-10.1.1-vitest"
    assert fake.calls == [NODE_ARGV, NPM_ARGV]
    assert seen[0][0].startswith("stryker-10.1.1-vitest.tmp-") and seen[0][1] == {"private": True}
    assert [p.name for p in _tools(repo).iterdir()] == ["stryker-10.1.1-vitest"]
    core = final / "node_modules" / "@stryker-mutator" / "core"
    assert tool == MutatorTool(("node", str(core / "bin" / "stryker.js")), "10.1.1", "codemate")


def test_setup_reuses_an_installed_tool(tmp_path):
    repo = _repo(tmp_path)
    fake = _setup_executor((_npm_install, _install_ok))
    first = StrykerMutator().setup(repo, ROOT, fake)
    second = StrykerMutator().setup(repo, ROOT, fake)
    assert first == second and len(_npm_calls(fake)) == 1


def test_concurrent_setups_install_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    repo = _repo(tmp_path)

    def slow_install(cmd, cwd):
        import time
        time.sleep(0.2)
        return _install_ok(cmd, cwd)

    fake = _setup_executor((_npm_install, slow_install))
    with ThreadPoolExecutor(4) as pool:
        tools = list(pool.map(lambda _: StrykerMutator().setup(repo, ROOT, fake), range(4)))
    assert len(set(tools)) == 1 and len(_npm_calls(fake)) == 1
    assert [p.name for p in _tools(repo).iterdir()] == ["stryker-10.1.1-vitest"]


def test_failed_install_leaves_nothing_behind(tmp_path):
    repo = _repo(tmp_path)

    def fail(cmd, cwd):
        _package(cwd, "half-installed", "1.0.0")
        return CompletedCommand(1, "", "npm error code ENOTFOUND\nnpm error network request failed", 3.0)

    with pytest.raises(MutatorUnavailable) as e:
        StrykerMutator().setup(repo, ROOT, _setup_executor((_npm_install, fail)))
    assert str(e.value) == "could not install Stryker: npm error code ENOTFOUND"
    assert list(_tools(repo).iterdir()) == []


def test_failed_install_without_npm_error_lines_uses_the_first_output_line(tmp_path):
    repo = _repo(tmp_path)
    fake = _setup_executor((_npm_install, lambda cmd, cwd: CompletedCommand(1, "\nsomething broke\n", "", 1.0)))
    with pytest.raises(MutatorUnavailable, match="^could not install Stryker: something broke$"):
        StrykerMutator().setup(repo, ROOT, fake)


def test_setup_without_npm(tmp_path):
    repo = _repo(tmp_path)
    with pytest.raises(MutatorUnavailable) as e:
        StrykerMutator().setup(repo, ROOT, _setup_executor())
    assert str(e.value) == "npm not available"
    assert list(_tools(repo).iterdir()) == []


def test_setup_needs_vitest_reachable_from_the_repo_top(tmp_path):
    repo = _repo(tmp_path, vitest=False)
    if any((d / "node_modules" / "vitest" / "package.json").is_file() for d in repo.parents):
        pytest.skip("a parent of the temp dir has node_modules/vitest")
    _package(repo / "apps" / "web", "vitest", "5.1.2")  # only the root's own copy: not reachable from the tools
    root = ProjectRoot("apps/web", "typescript", "vitest")
    fake = _setup_executor((_npm_install, _install_ok))
    with pytest.raises(MutatorUnavailable) as e:
        StrykerMutator().setup(repo, root, fake)
    assert str(e.value).startswith("vitest is not in")
    assert fake.calls == [] and not _tools(repo).exists()


@pytest.mark.parametrize("runner", ["vitest", "jest"])
def test_a_nested_root_whose_runner_is_hoisted_is_skipped_up_front(tmp_path, runner):
    repo = _repo(tmp_path)
    _package(repo, runner, "30.0.0")  # only at the repo top
    (repo / "apps" / "web").mkdir(parents=True)
    fake = _setup_executor((_npm_install, _install_ok))
    with pytest.raises(MutatorUnavailable) as e:
        StrykerMutator().setup(repo, ProjectRoot("apps/web", "typescript", runner), fake)
    assert str(e.value) == HOISTED
    assert fake.calls == [] and not _tools(repo).exists()


@pytest.mark.parametrize("runner", ["vitest", "jest"])
def test_a_nested_root_with_its_own_runner_proceeds(tmp_path, runner):
    repo = _repo(tmp_path)  # vitest at the repo top too: Codemate's own copy loads it from there
    _package(repo / "apps" / "web", runner, "30.0.0")

    def install(cmd, cwd):
        _package(cwd, "@stryker-mutator/core", STRYKER_VERSION)
        return CompletedCommand(0, "", "", 1.0)

    fake = _setup_executor((_npm_install, install))
    tool = StrykerMutator().setup(repo, ProjectRoot("apps/web", "typescript", runner), fake)
    assert (tool.source, fake.calls[0]) == ("codemate", NODE_ARGV)
    assert [c[-1] for c in _npm_calls(fake)] == [f"@stryker-mutator/{runner}-runner@10.1.1"]


def test_the_repo_top_root_needs_no_runner_of_its_own(tmp_path):
    repo = _repo(tmp_path)
    tool = StrykerMutator().setup(repo, ProjectRoot("", "typescript", "jest"), _setup_executor((_npm_install, _install_ok)))
    assert tool.source == "codemate"


def test_setup_without_node(tmp_path):
    repo = _repo(tmp_path)
    fake = FakeExecutor([(_npm_install, _install_ok)])  # node --version: 127
    with pytest.raises(MutatorUnavailable) as e:
        StrykerMutator().setup(repo, ROOT, fake)
    assert str(e.value) == "node not available"
    assert fake.calls == [NODE_ARGV] and not _tools(repo).exists()


@pytest.mark.parametrize("own_stryker", [False, True])
def test_setup_needs_node_22(tmp_path, own_stryker):
    repo = _repo(tmp_path)
    if own_stryker:
        _package(repo, "@stryker-mutator/core", "10.0.2")
        _package(repo, "@stryker-mutator/vitest-runner", "10.0.2")
    fake = _setup_executor((_npm_install, _install_ok), node="v20.11.1")
    with pytest.raises(MutatorUnavailable) as e:
        StrykerMutator().setup(repo, ROOT, fake)
    assert str(e.value) == "Stryker 10 needs Node 22 or newer (found v20.11.1)"
    assert fake.calls == [NODE_ARGV] and not _tools(repo).exists()


def test_node_version_runs_in_the_root(tmp_path):
    repo = _repo(tmp_path)
    _package(repo / "apps" / "web", "vitest", "5.1.2")
    seen = []

    def node(cmd, cwd):
        seen.append(cwd)
        return CompletedCommand(0, "v24.14.0\n", "", 0.1)

    StrykerMutator().setup(repo, ProjectRoot("apps/web", "typescript", "vitest"),
                           FakeExecutor([(_node_version, node), (_npm_install, _install_ok)]))
    assert seen == [repo / "apps" / "web"]


def test_node_runner_is_skipped_until_m3():
    mutator = ADAPTERS["typescript"].mutator
    assert isinstance(mutator, StrykerMutator) and mutator.tool == "stryker"
    assert mutator.skip_reason(ProjectRoot("", "typescript", "node")) == "node:test mutation testing arrives in M3"
    assert mutator.skip_reason(ROOT) is None
    assert mutator.skip_reason(ProjectRoot("", "typescript", "jest")) is None


def test_python_mutator_is_skipped_until_m4(tmp_path):
    mutator = ADAPTERS["python"].mutator
    root = ProjectRoot("", "python", "pytest")
    assert mutator.tool == "mutmut"
    assert mutator.skip_reason(root) == "Python mutation testing arrives in M4"
    with pytest.raises(MutatorUnavailable, match="M4"):
        mutator.setup(tmp_path, root, FakeExecutor())


def test_stryker_error():
    assert stryker_error(ERROR_LINE) == "One or more tests failed in the initial test run"
    assert stryker_error("INFO a\nsomething else\n\n") == "something else"
    assert stryker_error("") is None


def test_run_batch_failure_reports_the_error_and_removes_the_sandbox(tmp_path):
    repo = _repo(tmp_path)
    sandboxes = []

    def fail(cmd, cwd):
        sandbox = Path(_config_of(cmd)["tempDirName"])
        (sandbox / "sandbox-123").mkdir(parents=True)
        (sandbox / "sandbox-123" / "a.ts").write_text("x", encoding="utf-8")
        sandboxes.append(sandbox)
        return CompletedCommand(1, f"12:00:00 (4242) INFO ProjectReader Found 1 file\n{ERROR_LINE}\n", "", 2.0)

    ctx = _ctx(repo, FakeExecutor([(_stryker, fail)]))
    result = StrykerMutator().run_batch(ctx, ROOT, TOOL, Batch(1, (LineRange("src/a.ts", 1, 2),), ()), 2, 1)
    assert (result.mutants, result.raw_ref, result.error) == ([], None, "One or more tests failed in the initial test run")
    log = ctx.run.dir / "raw" / "mutation" / "root-typescript" / "batch-1.log"
    assert "One or more tests failed" in log.read_text(encoding="utf-8")
    assert sandboxes == [sandbox_dir(repo, ctx.run.dir.name, "root-typescript", 1)]
    assert not sandboxes[0].exists()
    assert not sandboxes[0].parent.parent.exists()  # <run-id>-<digest>/ is pruned once empty
    assert (Path(tempfile.gettempdir()) / "codemate").is_dir()  # ...but the cleanup stops at <tempdir>/codemate


def test_sandbox_dir_differs_between_repos_with_the_same_run_id(tmp_path):
    run_id = "2026-12-09T12-00-00Z"
    first = sandbox_dir(tmp_path / "one" / "repo", run_id, "root-typescript", 3)
    second = sandbox_dir(tmp_path / "two" / "repo", run_id, "root-typescript", 3)
    assert first != second
    digest = hashlib.sha1((tmp_path / "one" / "repo").absolute().as_posix().encode("utf-8")).hexdigest()[:8]
    assert first == Path(tempfile.gettempdir()) / "codemate" / f"{run_id}-{digest}" / "root-typescript" / "batch-3"
    assert sandbox_dir(tmp_path / "one" / "repo", run_id, "root-typescript", 3) == first


def test_run_batch_without_a_report_is_an_error(tmp_path):
    repo = _repo(tmp_path)
    ctx = _ctx(repo, FakeExecutor([(_stryker, lambda cmd, cwd: CompletedCommand(0, "", "", 1.0))]))
    result = StrykerMutator().run_batch(ctx, ROOT, TOOL, Batch(1, (LineRange("src/a.ts", 1, 2),), ()), 2, 1)
    assert (result.raw_ref, result.error) == (None, "exit code 0")


def test_run_batch_timeout(tmp_path):
    repo = _repo(tmp_path)
    ctx = _ctx(repo, FakeExecutor([(_stryker, lambda cmd, cwd: CompletedCommand(124, ERROR_LINE, "", 1800.0))]))
    result = StrykerMutator().run_batch(ctx, ROOT, TOOL, Batch(1, (LineRange("src/a.ts", 1, 2),), ()), 2, 1)
    assert (result.mutants, result.raw_ref, result.error) == ([], None, "timed out after 30 minutes")


def test_run_batch_sets_the_worker(tmp_path):
    repo = _repo(tmp_path)
    calls = []

    def succeed(cmd, cwd):
        calls.append((cmd, cwd))
        shutil.copyfile(DATA / "stryker-report.json", _config_of(cmd)["jsonReporter"]["fileName"])
        return CompletedCommand(0, "done\n", "", 5.0)

    fake = FakeExecutor([(_stryker, succeed)])
    ctx = _ctx(repo, fake)
    batch = Batch(2, (LineRange("src/billing.ts", 11, 20),), ("test/billing.test.ts",))
    result = StrykerMutator().run_batch(ctx, ROOT, TOOL, batch, 2, 3)
    assert fake.envs == [{"CODEMATE_WORKER": "3", "FORCE_COLOR": "0"}]
    config = ctx.run.dir / "raw" / "mutation" / "root-typescript" / "batch-2.config.json"
    assert calls == [(["node", "/tools/stryker.js", "run", str(config)], repo)]
    assert _config_of(calls[0][0])["mutate"] == ["src/billing.ts:11-20"]
    assert (result.error, result.raw_ref) == (None, "raw/mutation/root-typescript/batch-2.json")
    assert any(m.status is MutantStatus.SURVIVED for m in result.mutants)
