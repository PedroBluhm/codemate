"""Python (pytest) adapter."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from codemate.adapters import command_prefix, find_files, matches_any
from codemate.adapters.mutation import UnsupportedMutator
from codemate.adapters.ruff import RuffLinter
from codemate.config import TestOverride
from codemate.scope.roots import ProjectRoot

_TEST_GLOBS = ["**/test_*.py", "**/*_test.py"]


def _venv_python(base: Path) -> Path:
    sub = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    return base.joinpath(".venv", *sub)


def python_for(repo: Path, root: ProjectRoot, ov: TestOverride | None) -> str:
    """Interpreter for a root: override, then the root's venv, then the repo's venv, then ``python``."""
    if ov is not None and ov.python:
        return ov.python
    for base in (repo / root.path, repo):
        candidate = _venv_python(base)
        if candidate.is_file():
            return str(candidate)
    return "python"


class PythonAdapter:
    language = "python"
    linter = RuffLinter(python_for)
    mutator = UnsupportedMutator("mutmut", "Python mutation testing arrives in M4")

    def is_test_file(self, path: str) -> bool:
        name = PurePosixPath(path).name
        return matches_any(name, ["test_*.py", "*_test.py"])

    def test_files(self, repo: Path, root: ProjectRoot, ov: TestOverride | None) -> list[str]:
        globs = ov.files if ov is not None and ov.files is not None else _TEST_GLOBS
        return find_files(repo / root.path, globs)

    def build_command(self, root: ProjectRoot, ov: TestOverride | None) -> str | None:
        return ov.build if ov is not None else None

    def coverage_command(
        self, repo: Path, root: ProjectRoot, test_file: str, out_dir: Path, ov: TestOverride | None
    ) -> list[str]:
        prefix = command_prefix(ov, [python_for(repo, root, ov), "-m", "pytest"])
        return [
            *prefix, test_file, "-q", "-p", "no:cacheprovider",
            f"--cov={repo / root.path}", f"--cov-report=lcov:{out_dir}/lcov.info",
        ]

    def coverage_env(self, out_dir: Path) -> dict[str, str]:
        # Keep coverage.py's data file out of the project tree, apart per test file,
        # and the target's own bytecode (__pycache__/) out of it too.
        return {"COVERAGE_FILE": str(out_dir / ".coverage"), "PYTHONDONTWRITEBYTECODE": "1"}

    def lcov_path(self, out_dir: Path) -> Path:
        return out_dir / "lcov.info"

    def provider_hint(self, root: ProjectRoot) -> str | None:
        return "pytest-cov"
