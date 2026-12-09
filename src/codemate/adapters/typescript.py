"""TypeScript / JavaScript adapter: vitest, jest and the node test runner."""
from __future__ import annotations

from pathlib import Path

from codemate.adapters import command_prefix, find_files, matches_any
from codemate.adapters.eslint import EslintLinter
from codemate.adapters.stryker import StrykerMutator
from codemate.config import TestOverride
from codemate.scope.roots import ProjectRoot

_TEST_GLOBS: dict[str, list[str]] = {
    "vitest": ["**/*.{test,spec}.?(c|m)[jt]s?(x)"],
    "jest": ["**/__tests__/**/*.[jt]s?(x)", "**/*.{test,spec}.[jt]s?(x)"],
    "node": [
        "**/*.test.?(c|m)js", "**/*-test.?(c|m)js", "**/*_test.?(c|m)js",
        "**/test-*.?(c|m)js", "**/test/**/*.?(c|m)js",
    ],
}
_ANY_TEST = [g for globs in _TEST_GLOBS.values() for g in globs]


class TypeScriptAdapter:
    language = "typescript"
    linter = EslintLinter()
    mutator = StrykerMutator()

    def is_test_file(self, path: str) -> bool:
        return matches_any(path, _ANY_TEST)

    def test_files(self, repo: Path, root: ProjectRoot, ov: TestOverride | None) -> list[str]:
        if ov is not None and ov.files is not None:
            globs = ov.files
        else:
            globs = _TEST_GLOBS[root.test_runner]
        return find_files(repo / root.path, globs)

    def build_command(self, root: ProjectRoot, ov: TestOverride | None) -> str | None:
        return ov.build if ov is not None else None

    def coverage_command(
        self, repo: Path, root: ProjectRoot, test_file: str, out_dir: Path, ov: TestOverride | None
    ) -> list[str]:
        runner = root.test_runner
        if runner == "vitest":
            return [
                *command_prefix(ov, ["npx", "vitest", "run"]), test_file,
                "--coverage.enabled", "--coverage.reporter=lcovonly",
                f"--coverage.reportsDirectory={out_dir}",
            ]
        if runner == "jest":
            # A bare argument is a regex over every test path, so it can pull in other test files.
            return [
                *command_prefix(ov, ["npx", "jest"]), "--runTestsByPath", test_file,
                "--coverage", "--coverageReporters=lcovonly", f"--coverageDirectory={out_dir}",
            ]
        return [
            *command_prefix(ov, ["node", "--test"]),
            "--experimental-test-coverage", "--test-reporter=lcov",
            f"--test-reporter-destination={out_dir}/lcov.info", test_file,
        ]

    def coverage_env(self, out_dir: Path) -> dict[str, str]:
        return {}

    def lcov_path(self, out_dir: Path) -> Path:
        return out_dir / "lcov.info"

    def provider_hint(self, root: ProjectRoot) -> str | None:
        return "@vitest/coverage-v8" if root.test_runner == "vitest" else None
