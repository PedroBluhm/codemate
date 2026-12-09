"""Language adapters: how to find, build and run a project's tests under coverage."""
from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterable
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Protocol

from codemate.adapters.lint import Linter
from codemate.adapters.mutation import Mutator
from codemate.config import TestOverride
from codemate.scope.roots import ProjectRoot

SKIP_DIRS = frozenset({"node_modules", ".venv", ".codemate", ".git"})


class LanguageAdapter(Protocol):
    language: str
    linter: Linter
    mutator: Mutator

    def is_test_file(self, path: str) -> bool: ...

    def test_files(self, repo: Path, root: ProjectRoot, ov: TestOverride | None) -> list[str]: ...

    def build_command(self, root: ProjectRoot, ov: TestOverride | None) -> str | None: ...

    def coverage_command(
        self, repo: Path, root: ProjectRoot, test_file: str, out_dir: Path, ov: TestOverride | None
    ) -> list[str]: ...

    def coverage_env(self, out_dir: Path) -> dict[str, str]: ...

    def lcov_path(self, out_dir: Path) -> Path: ...

    def provider_hint(self, root: ProjectRoot) -> str | None: ...


def _group(body: str, sep: str) -> str:
    return "(?:" + "|".join(re.escape(part) for part in body.split(sep)) + ")"


@cache
def glob_regex(glob: str) -> re.Pattern[str]:
    """Compile a glob with ``**``, ``?(a|b)`` optional groups, ``{a,b}`` alternation and ``[..]`` classes."""
    out: list[str] = []
    i = 0
    while i < len(glob):
        rest = glob[i:]
        if rest.startswith("**/"):
            out.append("(?:.*/)?")
            i += 3
        elif rest.startswith("**"):
            out.append(".*")
            i += 2
        elif rest.startswith("?(") and ")" in rest:
            end = rest.index(")")
            out.append(_group(rest[2:end], "|") + "?")
            i += end + 1
        elif rest.startswith("{") and "}" in rest:
            end = rest.index("}")
            out.append(_group(rest[1:end], ","))
            i += end + 1
        elif rest.startswith("[") and "]" in rest[1:]:
            end = rest.index("]", 1)
            out.append(rest[: end + 1])
            i += end + 1
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches_any(path: str, globs: Iterable[str]) -> bool:
    return any(glob_regex(g).match(path) for g in globs)


def find_files(base: Path, globs: Iterable[str]) -> list[str]:
    """Files under ``base`` matching any glob, as sorted POSIX paths relative to ``base``."""
    patterns = list(globs)
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            rel = PurePosixPath(Path(dirpath, name).relative_to(base).as_posix()).as_posix()
            if matches_any(rel, patterns):
                found.append(rel)
    return sorted(found)


def command_prefix(override: TestOverride | None, default: list[str]) -> list[str]:
    """The tokens before the test file: ``ov.command`` (shell-split) if set, else ``default``."""
    if override is not None and override.command:
        return shlex.split(override.command, posix=True)
    return list(default)


from codemate.adapters.python import PythonAdapter
from codemate.adapters.typescript import TypeScriptAdapter

ADAPTERS: dict[str, LanguageAdapter] = {
    "typescript": TypeScriptAdapter(),
    "python": PythonAdapter(),
}
