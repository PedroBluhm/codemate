"""Phase 4 coverage runs: one test file at a time under coverage, then the test map."""
from __future__ import annotations

import hashlib
import json
import shlex
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from codemate.adapters import ADAPTERS
from codemate.config import TestOverride
from codemate.coverage.lcov import CoverageMap, parse_lcov, union
from codemate.exec import CompletedCommand
from codemate.model import PhaseStatus
from codemate.phases.base import PhaseContext
from codemate.scope.roots import ProjectRoot

TestMap = dict[str, dict[int, list[str]]]

RUN_TIMEOUT_S = 600


@dataclass
class CoverageResult:
    status: PhaseStatus
    coverage: CoverageMap
    test_map: TestMap
    test_files: list[str] = field(default_factory=list)


@dataclass
class _Run:
    test_file: str
    cmd: list[str]
    lcov: Path
    env: dict[str, str]
    result: CompletedCommand | None = None


def _first_line(*texts: str) -> str:
    for text in texts:
        for line in text.splitlines():
            if line.strip():
                return line.strip()
    return ""


def _cache_key(root: ProjectRoot, head_sha: str, files: list[str], ov: TestOverride | None) -> str:
    override = [ov.command, ov.files, ov.python, ov.build] if ov is not None else None
    payload = json.dumps(
        [root.path, root.language, head_sha, root.test_runner, sorted(files), override],
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _cache_path(ctx: PhaseContext, key: str) -> Path:
    return ctx.repo / ".codemate" / "cache" / f"testmap-{key}.json"


def _load_cache(path: Path) -> tuple[CoverageMap, TestMap] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        coverage = {f: {int(n): int(c) for n, c in h.items()} for f, h in data["coverage"].items()}
        test_map = {
            f: {int(n): list(t) for n, t in lines.items()} for f, lines in data["test_map"].items()
        }
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return None
    return coverage, test_map


def _store_cache(path: Path, coverage: CoverageMap, test_map: TestMap) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"coverage": coverage, "test_map": test_map}), encoding="utf-8")
    except OSError:
        pass  # a cache that cannot be written only costs a rerun


def _execute(ctx: PhaseContext, root_dir: Path, run: _Run) -> None:
    assert ctx.slots is not None
    with ctx.slots.hold(1) as worker:
        env = {**run.env, "CODEMATE_WORKER": str(worker)}
        run.result = ctx.executor.run(run.cmd, cwd=root_dir, env=env, timeout=RUN_TIMEOUT_S)


def _build_test_map(
    ctx: PhaseContext, root: ProjectRoot, root_dir: Path, runs: list[_Run]
) -> tuple[CoverageMap, TestMap]:
    maps: list[CoverageMap] = []
    sources: dict[str, dict[int, set[str]]] = {}
    for run in runs:
        if not run.lcov.is_file():
            continue
        text = run.lcov.read_text(encoding="utf-8", errors="replace")
        per_file = parse_lcov(text, ctx.repo, root_dir)
        maps.append(per_file)
        repo_test = (PurePosixPath(root.path) / run.test_file).as_posix()
        for source, hits in per_file.items():
            by_line = sources.setdefault(source, {})
            for number, count in hits.items():
                if count > 0:
                    by_line.setdefault(number, set()).add(repo_test)
    test_map = {
        source: {n: sorted(tests) for n, tests in sorted(by_line.items())}
        for source, by_line in sources.items()
    }
    return union(maps), test_map


def run_coverage(ctx: PhaseContext, root: ProjectRoot) -> CoverageResult:
    started = time.monotonic()
    test_files: list[str] = []

    def result(status: str, reason: str | None = None, cov=None, tmap=None) -> CoverageResult:
        ps = PhaseStatus(
            4, root.path, "coverage", status, reason, None, time.monotonic() - started,
            language=root.language,
        )  # fmt: skip
        return CoverageResult(ps, cov or {}, tmap or {}, test_files)

    ov = ctx.config.test_override(root.path, root.language)
    adapter = ADAPTERS[root.language]
    root_dir = ctx.repo / root.path
    files = adapter.test_files(ctx.repo, root, ov)
    if not files:
        return result("skipped", "no test files found")
    test_files = [(PurePosixPath(root.path) / f).as_posix() for f in files]

    cache = None
    if not ctx.changes.dirty:
        cache = _cache_path(ctx, _cache_key(root, ctx.changes.head_sha, files, ov))
        cached = _load_cache(cache)
        if cached is not None:
            return result("ran", "cached", *cached)

    build = adapter.build_command(root, ov)
    if build:
        built = ctx.executor.run(shlex.split(build), cwd=root_dir, timeout=RUN_TIMEOUT_S)
        if built.returncode != 0:
            detail = _first_line(built.stderr, built.stdout) or f"exit code {built.returncode}"
            return result("failed", f"build failed: {detail}")

    runs: list[_Run] = []
    for i, test_file in enumerate(files):
        out_dir = ctx.run.raw_dir("coverage", root.slug, str(i))
        cmd = adapter.coverage_command(ctx.repo, root, test_file, out_dir, ov)
        runs.append(_Run(test_file, cmd, adapter.lcov_path(out_dir), adapter.coverage_env(out_dir)))

    workers = max(1, ctx.jobs) if ctx.config.mutation.parallel else 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda r: _execute(ctx, root_dir, r), runs))

    codes = [r.result.returncode if r.result is not None else 127 for r in runs]
    if all(c == 127 for c in codes):
        return result("skipped", f"test runner not available: {runs[0].cmd[0]}")
    good = [r for r, c in zip(runs, codes, strict=True) if c == 0]
    if not good:
        return result("failed", "tests failed")
    failed = len(runs) - len(good)

    if not any(r.lcov.is_file() for r in good):
        reason = "coverage provider not installed"
        hint = adapter.provider_hint(root)
        return result("skipped", f"{reason}: {hint}" if hint else reason)
    coverage, test_map = _build_test_map(ctx, root, root_dir, good)
    if failed:
        reason = f"{failed} of {len(runs)} test files failed; coverage is partial"
        return result("ran", reason, coverage, test_map)
    if cache is not None:
        _store_cache(cache, coverage, test_map)
    return result("ran", None, coverage, test_map)
