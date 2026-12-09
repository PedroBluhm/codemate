"""Change scope from git: files and changed lines against the merge-base."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from codemate.model import Location, Scope
from codemate.store import OWN_DIR

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
# Pathspec for every git query: the whole tree except Codemate's own output.
_SCOPE = ("--", ".", f":(exclude){OWN_DIR}")


class ScopeError(Exception):
    pass


@dataclass
class ChangeSet:
    mode: Literal["changed", "all"]
    base_ref: str
    base_sha: str
    head_sha: str
    dirty: bool
    files: list[str]
    changed_lines: dict[str, set[int]]

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "base_ref": self.base_ref,
            "base_sha": self.base_sha,
            "head_sha": self.head_sha,
            "dirty": self.dirty,
            "files": list(self.files),
            "changed_lines": {f: sorted(ls) for f, ls in self.changed_lines.items()},
        }

    @classmethod
    def from_dict(cls, d: dict) -> ChangeSet:
        return cls(
            mode=d["mode"],
            base_ref=d["base_ref"],
            base_sha=d["base_sha"],
            head_sha=d["head_sha"],
            dirty=d["dirty"],
            files=list(d["files"]),
            changed_lines={f: set(ls) for f, ls in d["changed_lines"].items()},
        )


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            check=False,
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as e:  # git not installed, or cwd unusable
        raise ScopeError(f"could not run git in {repo}: {e}") from None


def _git_ok(repo: Path, *args: str) -> str:
    result = _git(repo, *args)
    if result.returncode != 0:
        raise ScopeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def _parse_diff(diff: str) -> tuple[dict[str, set[int]], set[str]]:
    """Return (changed lines per file, files renamed without content change)."""
    changed: dict[str, set[int]] = {}
    renamed: set[str] = set()
    current: str | None = None
    in_hunk = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            current = None
            in_hunk = False
        elif not in_hunk and line.startswith("rename to "):
            renamed.add(line[len("rename to "):])
        elif not in_hunk and line.startswith("+++ "):
            target = line[4:].split("\t")[0]
            current = None if target == "/dev/null" else target.removeprefix("b/")
        elif current is not None and (m := _HUNK.match(line)):
            start = int(m.group(1))
            count = 1 if m.group(2) is None else int(m.group(2))
            if count == 0:
                touched = {n for n in (start, start + 1) if n >= 1}
            else:
                touched = set(range(start, start + count))
            changed.setdefault(current, set()).update(touched)
            in_hunk = True
    for path in renamed:
        changed.setdefault(path, set())
    return changed, renamed


def _line_count(path: Path) -> int | None:
    """Lines in a regular file; None for a directory (an untracked nested repository) or an unreadable file."""
    if not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def repo_toplevel(path: Path) -> Path:
    """The top-level directory of the git work tree that contains ``path``."""
    path = Path(path)
    if not path.is_dir():
        raise ScopeError(f"repo path does not exist or is not a directory: {path}")
    result = _git(path, "rev-parse", "--show-toplevel")
    if result.returncode != 0:
        raise ScopeError(f"not a git repository: {path}")
    return Path(result.stdout.strip()).resolve()


def collect_changes(repo: Path, base_ref: str, all_files: bool) -> ChangeSet:
    """Change set of the work tree at ``repo`` (its top level) against the merge-base with ``base_ref``."""
    repo = Path(repo)
    if _git(repo, "rev-parse", "--is-inside-work-tree").returncode != 0:
        raise ScopeError(f"not a git repository: {repo}")
    if _git(repo, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}").returncode != 0:
        raise ScopeError(f"base ref '{base_ref}' not found; pass --base")
    base_sha = _git_ok(repo, "merge-base", base_ref, "HEAD").strip()
    head_sha = _git_ok(repo, "rev-parse", "HEAD").strip()
    dirty = bool(_git_ok(repo, "status", "--porcelain", *_SCOPE).strip())

    diff = _git_ok(repo, "diff", "-U0", "--no-color", "--no-ext-diff", "-M",
                   "--src-prefix=a/", "--dst-prefix=b/", base_sha, *_SCOPE)
    changed, renamed = _parse_diff(diff)

    untracked: list[str] = []
    for rel in _git_ok(repo, "ls-files", "--others", "--exclude-standard", *_SCOPE).splitlines():
        count = _line_count(repo / rel) if rel else None
        if count is not None:
            untracked.append(rel)
            changed[rel] = set(range(1, count + 1))

    if all_files:
        tracked = [p for p in _git_ok(repo, "ls-files", *_SCOPE).splitlines() if p]
        candidates = set(tracked) | set(untracked)
    else:
        candidates = set(changed) | renamed | set(untracked)
    # A tracked file deleted from the work tree has nothing left to analyze.
    files = sorted(f for f in candidates if (repo / f).is_file())
    return ChangeSet("all" if all_files else "changed", base_ref, base_sha, head_sha, dirty, files, changed)


def classify(loc: Location, changes: ChangeSet) -> Scope:
    lines = changes.changed_lines.get(loc.file)
    if lines is None:
        return Scope.UNCHANGED
    if any(n in lines for n in range(loc.start_line, loc.end_line + 1)):
        return Scope.CHANGED_LINES
    return Scope.CHANGED_FILE
