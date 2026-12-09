"""Project roots: group changed files by their nearest manifest and detect the test runner."""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Literal

Language = Literal["typescript", "python"]
TestRunner = Literal["vitest", "jest", "node", "pytest"]

_EXTENSIONS: dict[str, Language] = {
    ".ts": "typescript", ".tsx": "typescript", ".js": "typescript", ".jsx": "typescript",
    ".mjs": "typescript", ".cjs": "typescript", ".py": "python",
}
_MANIFESTS: dict[Language, tuple[str, ...]] = {
    "typescript": ("package.json",),
    "python": ("pyproject.toml", "setup.cfg", "setup.py"),
}
_SKIP_DIRS = frozenset({"node_modules", ".venv", "dist", ".codemate"})


@dataclass(frozen=True)
class ProjectRoot:
    path: str
    language: Language
    test_runner: TestRunner

    @property
    def slug(self) -> str:
        """The root's identity (path and language) as one directory name, for raw tool output."""
        return f"{self.path.replace('/', '__') or 'root'}-{self.language}"


@dataclass
class RootFiles:
    root: ProjectRoot
    files: list[str]


@dataclass
class RootsResult:
    roots: list[RootFiles]
    orphans: list[str]


def language_of(path: str) -> Language | None:
    return _EXTENSIONS.get(PurePosixPath(path).suffix)


@cache
def _glob_regex(glob: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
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


def _is_dropped(path: str, ignore: Sequence[str]) -> bool:
    if _SKIP_DIRS.intersection(PurePosixPath(path).parts[:-1]):
        return True
    return any(_glob_regex(g).match(path) for g in ignore)


def _nearest_manifest_dir(repo: Path, path: str, language: Language) -> str | None:
    directory = PurePosixPath(path).parent
    while True:
        base = repo / directory.as_posix() if directory.as_posix() != "." else repo
        if any((base / m).is_file() for m in _MANIFESTS[language]):
            return "" if directory.as_posix() == "." else directory.as_posix()
        if directory.as_posix() == ".":
            return None
        directory = directory.parent


def _detect_runner(repo: Path, root_path: str, language: Language) -> TestRunner:
    if language == "python":
        return "pytest"
    try:
        data = json.loads((repo / root_path / "package.json").read_text(encoding="utf-8"))
        deps: set[str] = set()
        for key in ("dependencies", "devDependencies"):
            section = data.get(key)
            if isinstance(section, dict):
                deps.update(section)
    except (OSError, ValueError, AttributeError):
        return "node"
    if "vitest" in deps:
        return "vitest"
    if "jest" in deps:
        return "jest"
    return "node"


def find_roots(repo: Path, files: Iterable[str], ignore: Sequence[str]) -> RootsResult:
    grouped: dict[tuple[str, Language], list[str]] = {}
    orphans: list[str] = []
    for path in files:
        language = language_of(path)
        if language is None or _is_dropped(path, ignore):
            continue
        root_path = _nearest_manifest_dir(repo, path, language)
        if root_path is None:
            orphans.append(path)
        else:
            grouped.setdefault((root_path, language), []).append(path)
    roots = [
        RootFiles(ProjectRoot(p, lang, _detect_runner(repo, p, lang)), fs)
        for (p, lang), fs in sorted(grouped.items())
    ]
    return RootsResult(roots, orphans)
