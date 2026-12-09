"""Stryker 10 for TypeScript/JavaScript roots: find or install it, run one batch, read its JSON report."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

from codemate.adapters.mutation import (
    Batch,
    BatchResult,
    Mutant,
    MutantStatus,
    MutatorTool,
    MutatorUnavailable,
)
from codemate.coverage.lcov import repo_relative

if TYPE_CHECKING:
    from codemate.exec import CommandExecutor
    from codemate.phases.base import PhaseContext
    from codemate.scope.roots import ProjectRoot

STRYKER_VERSION = "10.1.1"
RUNNER_PACKAGES = {"vitest": "@stryker-mutator/vitest-runner", "jest": "@stryker-mutator/jest-runner"}
INSTALL_TIMEOUT_S = 600
BATCH_TIMEOUT_S = 1800
NODE_TIMEOUT_S = 60
NODE_MIN_MAJOR = 22

_HOISTED = "this root's dependencies are hoisted to the repo top; Stryker's sandbox can't resolve them yet"
_NODE_MAJOR = re.compile(r"v(\d+)\.")

_CORE = ("node_modules", "@stryker-mutator", "core")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_ERROR_LINE = re.compile(r"\bERROR\s+\S+\s+(.*)")
_LINE_BREAK = re.compile("\r\n?|[\n\u2028\u2029]")  # JavaScript's line terminators
_GLOB_CHARS = frozenset("[]{}*?()")  # with "(" escaped, "!", "+" and "@" start no extglob
_STATUS = {
    "Killed": MutantStatus.KILLED,
    "Survived": MutantStatus.SURVIVED,
    "NoCoverage": MutantStatus.NO_COVERAGE,
    "Timeout": MutantStatus.TIMEOUT,
    "CompileError": MutantStatus.ERROR,
    "RuntimeError": MutantStatus.ERROR,
    "Ignored": MutantStatus.IGNORED,
    "Pending": MutantStatus.IGNORED,
}
# Windows can refuse to rename a fresh node_modules while a scanner still holds one of its files.
_REPLACE_RETRIES = 20
_RETRY_SLEEP_S = 0.25

# One install lock per tools folder, shared by every thread of this process.
_INSTALL_LOCKS: dict[str, threading.Lock] = {}
_INSTALL_LOCKS_GUARD = threading.Lock()


def _install_lock(final: Path) -> threading.Lock:
    # Not Path.resolve(): on Windows it can return a "\\?\" form while folders are being created.
    key = os.path.normcase(os.path.abspath(final))
    with _INSTALL_LOCKS_GUARD:
        return _INSTALL_LOCKS.setdefault(key, threading.Lock())


def _version(package_json: Path) -> str | None:
    try:
        version = json.loads(package_json.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    return version if isinstance(version, str) else None


def _tool(core: Path, source: Literal["target", "codemate"]) -> MutatorTool:
    version = _version(core / "package.json") or STRYKER_VERSION
    return MutatorTool(("node", str(core / "bin" / "stryker.js")), version, source)


def _up_to(start: Path, top: Path) -> list[Path]:
    """``start`` and each parent up to and including ``top`` (``start`` must be inside ``top``)."""
    dirs = [start]
    while dirs[-1] != top and dirs[-1].parent != dirs[-1]:
        dirs.append(dirs[-1].parent)
    return dirs


def _targets_stryker(repo: Path, root: ProjectRoot, runner_pkg: str) -> MutatorTool | None:
    for base in _up_to(repo / root.path, repo):
        core = base.joinpath(*_CORE)
        version = _version(core / "package.json")
        runner_json = base / "node_modules" / runner_pkg / "package.json"
        if version and version.startswith("10.") and runner_json.is_file():
            return _tool(core, "target")
    return None


def _check_node(root_dir: Path, executor: CommandExecutor) -> None:
    """Raise ``MutatorUnavailable`` without node, or with a node older than Stryker 10 supports.

    A version it cannot read is let through: Stryker itself then reports what is wrong, per batch.
    """
    done = executor.run(["node", "--version"], root_dir, timeout=NODE_TIMEOUT_S)
    if done.returncode == 127:
        raise MutatorUnavailable("node not available")
    found = done.stdout.strip()
    major = _NODE_MAJOR.match(found)
    if major is not None and int(major.group(1)) < NODE_MIN_MAJOR:
        raise MutatorUnavailable(f"Stryker 10 needs Node {NODE_MIN_MAJOR} or newer (found {found})")


def _first_error_line(stdout: str, stderr: str) -> str:
    err = stderr.splitlines()
    for line in err:
        if line.startswith("npm error"):
            return line.strip()
    for line in [*err, *stdout.splitlines()]:
        if line.strip():
            return line.strip()
    return "no output"


def _move_into_place(staging: Path, final: Path) -> None:
    for attempt in range(_REPLACE_RETRIES):
        try:
            os.replace(staging, final)
            return
        except OSError as e:
            if final.joinpath(*_CORE, "package.json").is_file():  # another process installed it first
                shutil.rmtree(staging, ignore_errors=True)
                return
            if attempt == _REPLACE_RETRIES - 1:
                shutil.rmtree(staging, ignore_errors=True)
                reason = e.strerror or type(e).__name__  # no local paths in a skip reason
                raise MutatorUnavailable(f"could not install Stryker: {reason}") from e
            time.sleep(_RETRY_SLEEP_S)


def _install(final: Path, runner_pkg: str, executor: CommandExecutor) -> None:
    staging = final.with_name(f"{final.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "package.json").write_text('{"private": true}\n', encoding="utf-8")
    argv = [
        "npm", "install", "--no-audit", "--no-fund", "--omit=peer", "--legacy-peer-deps", "--ignore-scripts",
        f"@stryker-mutator/core@{STRYKER_VERSION}", f"{runner_pkg}@{STRYKER_VERSION}",
    ]
    try:
        done = executor.run(argv, staging, timeout=INSTALL_TIMEOUT_S)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if done.returncode != 0:
        shutil.rmtree(staging, ignore_errors=True)
        if done.returncode == 127:
            raise MutatorUnavailable("npm not available")
        raise MutatorUnavailable(f"could not install Stryker: {_first_error_line(done.stdout, done.stderr)}")
    _move_into_place(staging, final)


def _sandboxes_top() -> Path:
    return Path(tempfile.gettempdir()) / "codemate"


def sandbox_dir(repo: Path, run_id: str, root_slug: str, batch_number: int) -> Path:
    """Stryker's ``tempDirName`` for one batch, outside the repo.

    Run ids are unique only within a repo, so a digest of the repo's path keeps two repos (or two
    worktrees) whose runs start in the same second apart.
    """
    digest = hashlib.sha1(Path(os.path.abspath(repo)).as_posix().encode("utf-8")).hexdigest()[:8]
    return _sandboxes_top() / f"{run_id}-{digest}" / root_slug / f"batch-{batch_number}"


def _remove_sandbox(sandbox: Path) -> None:
    """Delete a batch's sandbox, then its parents below ``<tempdir>/codemate`` while they are empty."""
    shutil.rmtree(sandbox, ignore_errors=True)
    top = _sandboxes_top()
    for parent in sandbox.parents:
        if parent == top:
            return
        try:
            parent.rmdir()  # fails while another batch's sandbox is inside: that batch prunes it later
        except OSError:
            return


def _vitest_reachable(repo: Path) -> bool:
    return any((d / "node_modules" / "vitest" / "package.json").is_file() for d in [repo, *repo.parents])


def _root_relative(root_path: str, file: str) -> str:
    return PurePosixPath(file).relative_to(root_path).as_posix() if root_path else file


def _literal_glob(path: str) -> str:
    """``path`` as a pattern that Stryker's minimatch matches against that path alone.

    Stryker turns every backslash into ``/`` before matching, so each glob character goes in a
    one-character class instead (``[`` becomes ``[[]``). Brace expansion splits ``{a,b}`` on the raw
    text, before any class is read, so in a path with a ``{`` each comma becomes ``?``: any one character.
    A leading ``!`` would turn a ``mutate`` entry into an exclusion; ``./`` keeps it a path.
    """
    braces = "{" in path
    text = "".join(f"[{c}]" if c in _GLOB_CHARS else "?" if c == "," and braces else c for c in path)
    return f"./{text}" if text.startswith("!") else text


def batch_config(
    root_path: str, batch: Batch, runner: str, concurrency: int, sandbox: Path, report: Path
) -> dict:
    """The Stryker config for one batch; ``root_path`` is the root's repo-relative POSIX path."""
    return {
        "testRunner": runner,
        "plugins": [RUNNER_PACKAGES[runner]],
        "coverageAnalysis": "perTest",
        "concurrency": concurrency,
        "mutate": [f"{_literal_glob(_root_relative(root_path, r.file))}:{r.start}-{r.end}" for r in batch.ranges],
        "testFiles": [_literal_glob(_root_relative(root_path, f)) for f in batch.test_files],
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


def stryker_error(text: str) -> str | None:
    """The message of Stryker's first ERROR log line, else the last non-blank line."""
    lines = _ANSI.sub("", text).splitlines()
    for line in lines:
        found = _ERROR_LINE.search(line)
        if found:
            return found.group(1).strip()
    non_blank = [line.strip() for line in lines if line.strip()]
    return non_blank[-1] if non_blank else None


def _offset(source: str, starts: list[int], line: int, col: int) -> int:
    """Index into ``source`` of a 1-based (line, column); columns count UTF-16 code units, as in JavaScript."""
    if line > len(starts):
        return len(source)
    index = starts[max(line, 1) - 1]
    stop = starts[line] if line < len(starts) else len(source)
    units = 0
    while index < stop and units < col - 1:
        units += 2 if ord(source[index]) > 0xFFFF else 1
        index += 1
    return index


def _names(ids: list | None, tests: dict[str, str]) -> tuple[str, ...]:
    return tuple(tests.get(str(i), str(i)) for i in ids or [])


def parse_report(data: dict, repo: Path, root_dir: Path) -> list[Mutant]:
    """Mutants of a Stryker JSON report, with repo-relative files; files outside ``repo`` are dropped."""
    tests = {
        str(test["id"]): test.get("name", str(test["id"]))
        for test_file in (data.get("testFiles") or {}).values()
        for test in test_file.get("tests", [])
    }
    mutants: list[Mutant] = []
    for key, entry in (data.get("files") or {}).items():
        rel = repo_relative(key, repo, root_dir)
        if rel is None:
            continue
        source = entry.get("source", "")
        starts = [0, *(m.end() for m in _LINE_BREAK.finditer(source))]
        for raw in entry.get("mutants", []):
            start, end = raw["location"]["start"], raw["location"]["end"]
            begin = _offset(source, starts, start["line"], start["column"])
            stop = _offset(source, starts, end["line"], end["column"])
            mutants.append(Mutant(
                id=str(raw["id"]),
                file=rel,
                start_line=start["line"],
                start_col=start["column"],
                end_line=end["line"],
                end_col=end["column"],
                mutator=raw["mutatorName"],
                original=source[begin:stop],
                replacement=raw.get("replacement", ""),
                status=_STATUS.get(raw["status"], MutantStatus.ERROR),
                covered_by=_names(raw.get("coveredBy"), tests),
                killed_by=_names(raw.get("killedBy"), tests),
                static=bool(raw.get("static", False)),
                string_literal=raw["mutatorName"] == "StringLiteral",
            ))
    return sorted(mutants, key=lambda m: (m.file, m.start_line, m.start_col, m.id))


class StrykerMutator:
    tool = "stryker"

    def skip_reason(self, root: ProjectRoot) -> str | None:
        if root.test_runner == "node":
            return "node:test mutation testing arrives in M3"
        return None

    def setup(self, repo: Path, root: ProjectRoot, executor: CommandExecutor) -> MutatorTool:
        runner = root.test_runner
        runner_pkg = RUNNER_PACKAGES.get(runner)
        if runner_pkg is None:
            raise MutatorUnavailable(f"Stryker does not support the {runner} test runner")
        repo = Path(repo)
        root_dir = repo / root.path
        # The sandbox is a copy of the root alone: a nested root must resolve its runner from its own folder.
        if root.path and not (root_dir / "node_modules" / runner / "package.json").is_file():
            raise MutatorUnavailable(_HOISTED)
        own = _targets_stryker(repo, root, runner_pkg)
        # Codemate's copy loads vitest from above <repo>/.codemate/tools: check before any download.
        if own is None and runner == "vitest" and not _vitest_reachable(repo):
            raise MutatorUnavailable(
                "vitest is not in <repo>/node_modules, where Codemate's Stryker loads it from; add "
                "@stryker-mutator/core and @stryker-mutator/vitest-runner 10 to this root's devDependencies"
            )
        _check_node(root_dir, executor)
        if own is not None:
            return own
        final = repo / ".codemate" / "tools" / f"stryker-{STRYKER_VERSION}-{runner}"
        core = final.joinpath(*_CORE)
        if not (core / "package.json").is_file():
            with _install_lock(final):
                if not (core / "package.json").is_file():
                    _install(final, runner_pkg, executor)
        return _tool(core, "codemate")

    def run_batch(
        self, ctx: PhaseContext, root: ProjectRoot, tool: MutatorTool, batch: Batch,
        concurrency: int, worker: int,
    ) -> BatchResult:
        name = f"batch-{batch.number}"
        raw = ctx.run.raw_dir("mutation", root.slug)
        config, report, log = raw / f"{name}.config.json", raw / f"{name}.json", raw / f"{name}.log"
        sandbox = sandbox_dir(ctx.repo, ctx.run.dir.name, root.slug, batch.number)
        root_dir = Path(ctx.repo) / root.path
        settings = batch_config(root.path, batch, root.test_runner, concurrency, sandbox, report)
        config.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        try:
            done = ctx.executor.run(
                [*tool.command, "run", str(config)], root_dir,
                env={"CODEMATE_WORKER": str(worker), "FORCE_COLOR": "0"}, timeout=BATCH_TIMEOUT_S,
            )
            log.write_text(done.stdout + done.stderr, encoding="utf-8", newline="")
        finally:
            _remove_sandbox(sandbox)
        if done.returncode == 124:
            return BatchResult([], None, "timed out after 30 minutes")
        if done.returncode != 0 or not report.is_file():
            error = stryker_error(done.stdout + "\n" + done.stderr) or f"exit code {done.returncode}"
            return BatchResult([], None, error)
        data = json.loads(report.read_text(encoding="utf-8"))
        return BatchResult(parse_report(data, ctx.repo, root_dir), f"raw/mutation/{root.slug}/{name}.json")
