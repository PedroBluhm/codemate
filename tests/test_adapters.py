from __future__ import annotations

import os
from pathlib import Path

from codemate.adapters import ADAPTERS
from codemate.adapters.python import python_for
from codemate.config import TestOverride
from codemate.scope.roots import ProjectRoot


def _touch(base: Path, *names: str) -> None:
    for name in names:
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")


def test_vitest_coverage_command_shape(tmp_path):
    cmd = ADAPTERS["typescript"].coverage_command(
        tmp_path, ProjectRoot("", "typescript", "vitest"), "src/a.test.ts", tmp_path / "o", None
    )
    assert cmd == [
        "npx", "vitest", "run", "src/a.test.ts", "--coverage.enabled", "--coverage.reporter=lcovonly",
        f"--coverage.reportsDirectory={tmp_path / 'o'}",
    ]


def test_jest_node_and_pytest_command_shapes(tmp_path):
    out = tmp_path / "o"
    ts = ADAPTERS["typescript"]
    assert ts.coverage_command(tmp_path, ProjectRoot("", "typescript", "jest"), "a.test.ts", out, None) == [
        "npx", "jest", "--runTestsByPath", "a.test.ts", "--coverage", "--coverageReporters=lcovonly",
        f"--coverageDirectory={out}",
    ]
    assert ts.coverage_command(tmp_path, ProjectRoot("", "typescript", "node"), "a.test.js", out, None) == [
        "node", "--test", "--experimental-test-coverage", "--test-reporter=lcov",
        f"--test-reporter-destination={out}/lcov.info", "a.test.js",
    ]
    py = ADAPTERS["python"]
    ov = TestOverride(python="PY")
    assert py.coverage_command(tmp_path, ProjectRoot("", "python", "pytest"), "tests/test_a.py", out, ov) == [
        "PY", "-m", "pytest", "tests/test_a.py", "-q", "-p", "no:cacheprovider",
        f"--cov={tmp_path}", f"--cov-report=lcov:{out}/lcov.info",
    ]
    assert ts.lcov_path(out) == out / "lcov.info"
    assert py.lcov_path(out) == out / "lcov.info"


def test_command_override_replaces_leading_tokens(tmp_path):
    out = tmp_path / "o"
    root = ProjectRoot("", "typescript", "vitest")
    cmd = ADAPTERS["typescript"].coverage_command(
        tmp_path, root, "a.test.ts", out, TestOverride(command="pnpm exec vitest run")
    )
    assert cmd[:5] == ["pnpm", "exec", "vitest", "run", "a.test.ts"]
    assert cmd[5:] == [
        "--coverage.enabled", "--coverage.reporter=lcovonly", f"--coverage.reportsDirectory={out}"
    ]
    py = ADAPTERS["python"].coverage_command(
        tmp_path, ProjectRoot("", "python", "pytest"), "t.py", out, TestOverride(command="uv run pytest")
    )
    assert py[:4] == ["uv", "run", "pytest", "t.py"]


def test_jest_runs_exactly_the_given_test_file_under_an_override(tmp_path):
    # A bare jest argument is a regex: "test/a.test.js" would also run "legacy/test/a.test.js" and
    # credit its coverage to the wrong file in the test map.
    out = tmp_path / "o"
    cmd = ADAPTERS["typescript"].coverage_command(
        tmp_path, ProjectRoot("", "typescript", "jest"), "test/a.test.js", out, TestOverride(command="yarn jest")
    )
    assert cmd[:4] == ["yarn", "jest", "--runTestsByPath", "test/a.test.js"]


def test_build_command_comes_from_override(tmp_path):
    root = ProjectRoot("", "typescript", "vitest")
    ts = ADAPTERS["typescript"]
    assert ts.build_command(root, None) is None
    assert ts.build_command(root, TestOverride(build="npm run build")) == "npm run build"


def test_default_test_file_globs_per_runner(tmp_path):
    _touch(
        tmp_path,
        "src/a.test.ts", "src/b.spec.tsx", "src/c.test.mjs", "src/plain.ts", "src/x.test.py",
        "node_modules/p/z.test.ts", ".venv/lib/q.test.ts", ".codemate/r.test.ts",
        "src/__tests__/helper.ts", "test/one.js", "lib/thing-test.js", "lib/thing_test.cjs",
        "lib/test-thing.mjs", "lib/other.js",
        "tests/test_a.py", "pkg/b_test.py", "pkg/helper.py", ".venv/test_ignored.py",
    )
    ts = ADAPTERS["typescript"]
    vitest = ts.test_files(tmp_path, ProjectRoot("", "typescript", "vitest"), None)
    assert vitest == ["src/a.test.ts", "src/b.spec.tsx", "src/c.test.mjs"]
    jest = ts.test_files(tmp_path, ProjectRoot("", "typescript", "jest"), None)
    assert jest == ["src/__tests__/helper.ts", "src/a.test.ts", "src/b.spec.tsx"]
    node = ts.test_files(tmp_path, ProjectRoot("", "typescript", "node"), None)
    assert node == ["lib/test-thing.mjs", "lib/thing-test.js", "lib/thing_test.cjs", "src/c.test.mjs", "test/one.js"]
    pytest_files = ADAPTERS["python"].test_files(tmp_path, ProjectRoot("", "python", "pytest"), None)
    assert pytest_files == ["pkg/b_test.py", "tests/test_a.py"]


def test_test_files_are_relative_to_the_root_and_overridable(tmp_path):
    _touch(tmp_path, "web/src/a.test.ts", "web/e2e/b.check.ts", "other.test.ts")
    root = ProjectRoot("web", "typescript", "vitest")
    ts = ADAPTERS["typescript"]
    assert ts.test_files(tmp_path, root, None) == ["src/a.test.ts"]
    assert ts.test_files(tmp_path, root, TestOverride(files=["e2e/**/*.check.ts"])) == ["e2e/b.check.ts"]


def test_provider_hints():
    ts, py = ADAPTERS["typescript"], ADAPTERS["python"]
    assert ts.provider_hint(ProjectRoot("", "typescript", "vitest")) == "@vitest/coverage-v8"
    assert ts.provider_hint(ProjectRoot("", "typescript", "jest")) is None
    assert py.provider_hint(ProjectRoot("", "python", "pytest")) == "pytest-cov"


def test_is_test_file():
    ts, py = ADAPTERS["typescript"], ADAPTERS["python"]
    assert ts.is_test_file("src/a.test.ts") and ts.is_test_file("src/__tests__/a.ts")
    assert not ts.is_test_file("src/a.ts")
    assert py.is_test_file("tests/test_a.py") and py.is_test_file("a_test.py")
    assert not py.is_test_file("billing/rules.py")


def _venv_python(base: Path) -> Path:
    sub = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return base / ".venv" / sub


def test_python_interpreter_prefers_override_then_root_venv(tmp_path):
    root = ProjectRoot("svc", "python", "pytest")
    assert python_for(tmp_path, root, None) == "python"
    _touch(tmp_path, str(_venv_python(tmp_path).relative_to(tmp_path)))
    assert python_for(tmp_path, root, None) == str(_venv_python(tmp_path))
    _touch(tmp_path, str(_venv_python(tmp_path / "svc").relative_to(tmp_path)))
    assert python_for(tmp_path, root, None) == str(_venv_python(tmp_path / "svc"))
    assert python_for(tmp_path, root, TestOverride(python="/opt/py")) == "/opt/py"


def test_coverage_env_is_supplied_by_the_adapter(tmp_path):
    assert ADAPTERS["typescript"].coverage_env(tmp_path) == {}
    assert ADAPTERS["python"].coverage_env(tmp_path) == {
        "COVERAGE_FILE": str(tmp_path / ".coverage"),
        "PYTHONDONTWRITEBYTECODE": "1",  # no __pycache__/ in the target tree
    }
