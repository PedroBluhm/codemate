"""On-disk run store: ``<repo>/.codemate/runs/<id>/``.

The engine can run in a background process while CLI commands read the same files. Single-writer
rule: the engine is the only writer of ``run.json``, ``findings.jsonl``, ``dismissed.jsonl`` and
``heartbeat``; CLI commands write only ``annotations.jsonl``. Readers skip a half-written last line,
and both sides retry a file operation that Windows refuses while the other side has the file open.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from codemate.model import Annotation, Dismissed, Finding, PhaseStatus, RunInfo

_ENC = "utf-8"
OWN_DIR = ".codemate"
REPLACE_RETRIES = 40
RETRY_SLEEP_S = 0.05


# One lock per run directory, shared by every handle for that run.
_LOCKS: dict[Path, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _read_text(path: Path, errors: str = "strict") -> str:
    """Read a file, retrying while Windows refuses it because the writer is replacing it."""
    for attempt in range(REPLACE_RETRIES):
        try:
            return path.read_text(encoding=_ENC, errors=errors)
        except PermissionError:
            if attempt == REPLACE_RETRIES - 1:
                raise
            time.sleep(RETRY_SLEEP_S)
    raise AssertionError("unreachable")


class RunNotFound(Exception):
    pass


class RunHandle:
    def __init__(self, dir: Path) -> None:
        self.dir = dir
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(dir.resolve(), threading.RLock())

    # -- run.json ---------------------------------------------------------
    def write_info(self, info: RunInfo) -> None:
        with self._lock:
            self._write_atomic(self.dir / "run.json", json.dumps(info.to_dict(), indent=2))

    def read_info(self) -> RunInfo:
        with self._lock:
            return RunInfo.from_dict(self.read_json("run.json"))

    def update_phase(self, status: PhaseStatus) -> None:
        with self._lock:
            info = self.read_info()
            key = (status.phase, status.root, status.language, status.tool)
            phases = list(info.phases)
            for i, p in enumerate(phases):
                if (p.phase, p.root, p.language, p.tool) == key:
                    phases[i] = status
                    break
            else:
                phases.append(status)
            info.phases = phases
            self.write_info(info)

    # -- jsonl ------------------------------------------------------------
    def append_findings(self, findings: Iterable[Finding]) -> None:
        self._append_lines("findings.jsonl", [f.to_dict() for f in findings])

    def read_findings(self) -> list[Finding]:
        return [Finding.from_dict(d) for d in self._read_lines("findings.jsonl")]

    def append_annotation(self, a: Annotation) -> None:
        self._append_lines("annotations.jsonl", [{"kind": "annotation", **a.to_dict()}])

    def append_agent_finding(self, f: Finding) -> None:
        self._append_lines("annotations.jsonl", [{"kind": "finding", **f.to_dict()}])

    def read_annotations(self) -> dict[str, Annotation]:
        out: dict[str, Annotation] = {}
        for d in self._read_lines("annotations.jsonl"):
            if d.get("kind") == "annotation":
                a = Annotation.from_dict(d)
                out[a.finding_id] = a
        return out

    def read_agent_findings(self) -> list[Finding]:
        """One finding per id, in order of first appearance; a later record replaces an earlier one."""
        latest: dict[str, Finding] = {}
        for d in self._read_lines("annotations.jsonl"):
            if d.get("kind") == "finding":
                f = Finding.from_dict(d)
                latest[f.id] = f
        return list(latest.values())

    def append_dismissed(self, items: Iterable[Dismissed]) -> None:
        self._append_lines("dismissed.jsonl", [d.to_dict() for d in items])

    def read_dismissed(self) -> list[Dismissed]:
        return [Dismissed.from_dict(d) for d in self._read_lines("dismissed.jsonl")]

    # -- heartbeat --------------------------------------------------------
    def write_heartbeat(self, at: float) -> None:
        self._write_atomic(self.dir / "heartbeat", f"{at:.3f}\n")

    def read_heartbeat(self) -> float | None:
        try:
            return float(_read_text(self.dir / "heartbeat"))
        except (OSError, ValueError):
            return None

    # -- misc files -------------------------------------------------------
    def write_json(self, name: str, obj: Any) -> None:
        with self._lock:
            self._write_atomic(self.dir / name, json.dumps(obj, indent=2))

    def read_json(self, name: str) -> Any:
        return json.loads(_read_text(self.dir / name))

    def raw_dir(self, *parts: str) -> Path:
        path = self.dir.joinpath("raw", *parts)
        path.mkdir(parents=True, exist_ok=True)
        return path

    # -- internals --------------------------------------------------------
    def _append_lines(self, name: str, objs: list[dict]) -> None:
        if not objs:
            return
        data = "".join(json.dumps(o, ensure_ascii=False) + "\n" for o in objs)
        with self._lock, open(self.dir / name, "a", encoding=_ENC, newline="\n") as fh:
            fh.write(data)
            fh.flush()

    def _read_lines(self, name: str) -> list[dict]:
        path = self.dir / name
        with self._lock:
            if not path.exists():
                return []
            text = _read_text(path, errors="replace")
        # A last segment without its newline is a line the engine is still writing, possibly cut inside a
        # multi-byte character: decode leniently, since any replacement character lands in that tail.
        complete = text.split("\n")[:-1]
        return [json.loads(line) for line in complete if line.strip()]

    def _write_atomic(self, path: Path, text: str) -> None:
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding=_ENC, newline="\n") as fh:
            fh.write(text)
        for attempt in range(REPLACE_RETRIES):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == REPLACE_RETRIES - 1:
                    raise
                time.sleep(RETRY_SLEEP_S)


class RunStore:
    def __init__(self, repo: Path) -> None:
        self.root = Path(repo) / OWN_DIR

    @property
    def _runs(self) -> Path:
        return self.root / "runs"

    def new_run_id(self, now: datetime) -> str:
        base = now.strftime("%Y-%m-%dT%H-%M-%SZ")
        candidate, n = base, 1
        while (self._runs / candidate).exists():
            n += 1
            candidate = f"{base}-{n}"
        return candidate

    def create_run(self, info: RunInfo) -> RunHandle:
        run_dir = self._runs / info.id
        (run_dir / "raw").mkdir(parents=True, exist_ok=True)
        self._ignore_self()
        handle = RunHandle(run_dir)
        handle.write_info(info)
        with open(self._runs / "LATEST", "w", encoding=_ENC, newline="\n") as fh:
            fh.write(info.id + "\n")
        return handle

    def _ignore_self(self) -> None:
        """Keep ``.codemate/`` out of git, so a later run never reviews an earlier run's output."""
        ignore = self.root / ".gitignore"
        if not ignore.exists():
            with open(ignore, "w", encoding=_ENC, newline="\n") as fh:
                fh.write("*\n")

    def resolve(self, run_id: str = "latest") -> RunHandle:
        if run_id == "latest":
            latest = self._runs / "LATEST"
            if not latest.exists():
                raise RunNotFound("no runs found")
            run_id = latest.read_text(encoding=_ENC).strip()
        run_dir = self._runs / run_id
        if not (run_dir / "run.json").exists():
            raise RunNotFound(run_id)
        return RunHandle(run_dir)
