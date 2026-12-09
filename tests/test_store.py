import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from codemate.model import (
    Annotation,
    Dismissed,
    Evidence,
    Finding,
    Location,
    PhaseStatus,
    RunInfo,
    Scope,
    Severity,
)
from codemate.store import RunNotFound, RunStore


def make_info(id="2026-12-08T10-00-00Z"):
    return RunInfo(
        id=id,
        state="running",
        mode="changed",
        base_ref="main",
        base_sha="a" * 40,
        head_sha="b" * 40,
        dirty=False,
        roots=[{"path": ".", "language": "python"}],
        phases=[],
    )


def make_finding(line=1, id="CM-CPLX-00000001", origin="tool"):
    return Finding(
        id=id,
        phase=0,
        rule="CM-CPLX",
        severity=Severity.MEDIUM,
        language="python",
        location=Location("a.py", line, line + 1, "f"),
        scope=Scope.CHANGED_LINES,
        title="t",
        message="m \u00e9",
        evidence=Evidence("lizard", None, {"ccn": 12}),
        origin=origin,
    )


def make_annotation(finding_id, verdict):
    return Annotation(finding_id=finding_id, verdict=verdict, why="w", fix=None)


def test_create_run_writes_info_and_latest(tmp_path):
    store = RunStore(tmp_path)
    store.create_run(make_info(id="2026-12-08T10-00-00Z"))
    assert (tmp_path / ".codemate/runs/LATEST").read_text().strip() == "2026-12-08T10-00-00Z"
    assert store.resolve("latest").read_info().id == "2026-12-08T10-00-00Z"
    assert (tmp_path / ".codemate/runs/2026-12-08T10-00-00Z/raw").is_dir()


def test_resolve_by_id(tmp_path):
    store = RunStore(tmp_path)
    store.create_run(make_info(id="r1"))
    store.create_run(make_info(id="r2"))
    assert store.resolve("r1").read_info().id == "r1"
    assert store.resolve().read_info().id == "r2"


def test_findings_file_is_append_only(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    h.append_findings([make_finding(line=1)])
    first = (h.dir / "findings.jsonl").read_bytes()
    h.append_findings([make_finding(line=2)])
    assert (h.dir / "findings.jsonl").read_bytes().startswith(first)
    assert b"\r\n" not in (h.dir / "findings.jsonl").read_bytes()
    assert len(h.read_findings()) == 2
    assert h.read_findings()[0] == make_finding(line=1)


def test_concurrent_appends_do_not_interleave(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: h.append_findings([make_finding(line=n) for n in range(50)]), range(8)))
    assert len(h.read_findings()) == 400


def test_later_annotation_for_same_finding_wins(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    h.append_annotation(make_annotation("CM-DUP-1", "relevant"))
    h.append_annotation(make_annotation("CM-DUP-1", "noise"))
    assert h.read_annotations()["CM-DUP-1"].verdict == "noise"
    assert len(h.read_annotations()) == 1


def test_agent_findings_are_separate_from_tool_findings(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    h.append_agent_finding(make_finding(origin="agent", id="CM-SMELL-AI-1"))
    h.append_annotation(make_annotation("X", "relevant"))
    assert h.read_findings() == []
    assert h.read_agent_findings()[0].origin == "agent"
    assert list(h.read_annotations()) == ["X"]


def test_reads_on_empty_run_return_empty(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    assert h.read_findings() == []
    assert h.read_annotations() == {}
    assert h.read_agent_findings() == []


def test_resolve_unknown_run_raises(tmp_path):
    with pytest.raises(RunNotFound):
        RunStore(tmp_path).resolve("nope")
    with pytest.raises(RunNotFound):
        RunStore(tmp_path).resolve("latest")


def test_update_phase_replaces_matching_entry(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    h.update_phase(PhaseStatus(0, "", "lizard", "running"))
    h.update_phase(PhaseStatus(0, "", "lizard", "ran"))
    phases = h.read_info().phases
    assert len(phases) == 1
    assert phases[0].status == "ran"


def test_update_phase_is_thread_safe(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: h.update_phase(PhaseStatus(i, None, "t", "ran")), range(8)))
    assert sorted(p.phase for p in h.read_info().phases) == list(range(8))


def test_new_run_id_format_and_collision_suffix(tmp_path):
    store = RunStore(tmp_path)
    now = datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC)
    first = store.new_run_id(now)
    assert first == "2026-12-08T10-00-00Z"
    store.create_run(make_info(id=first))
    second = store.new_run_id(now)
    assert second == "2026-12-08T10-00-00Z-2"
    store.create_run(make_info(id=second))
    assert store.new_run_id(now) == "2026-12-08T10-00-00Z-3"


def test_json_roundtrip_and_raw_dir(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    h.write_json("scope.json", {"a": [1, "é"]})
    assert h.read_json("scope.json") == {"a": [1, "é"]}
    d = h.raw_dir("lizard", "py")
    assert d.is_dir() and d == h.dir / "raw" / "lizard" / "py"


def test_create_run_makes_codemate_dir_ignore_itself(tmp_path):
    RunStore(tmp_path).create_run(make_info())
    assert (tmp_path / ".codemate" / ".gitignore").read_text(encoding="utf-8") == "*\n"


def test_create_run_restores_a_missing_ignore_file_and_keeps_an_existing_one(tmp_path):
    store = RunStore(tmp_path)
    store.create_run(make_info(id="r1"))
    ignore = tmp_path / ".codemate" / ".gitignore"
    ignore.unlink()
    store.create_run(make_info(id="r2"))
    assert ignore.read_text(encoding="utf-8") == "*\n"
    ignore.write_text("runs/\n", encoding="utf-8")
    store.create_run(make_info(id="r3"))
    assert ignore.read_text(encoding="utf-8") == "runs/\n"


def test_update_phase_keeps_roots_of_different_languages_apart(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    h.update_phase(PhaseStatus(0, "", "lizard", "running", language="python"))
    h.update_phase(PhaseStatus(0, "", "lizard", "running", language="typescript"))
    h.update_phase(PhaseStatus(0, "", "lizard", "ran", language="python"))
    phases = h.read_info().phases
    assert [(p.language, p.status) for p in phases] == [("python", "ran"), ("typescript", "running")]


def test_later_agent_finding_with_the_same_id_replaces_the_earlier_one(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    first = make_finding(line=1, id="CM-CONV-1", origin="agent")
    other = make_finding(line=2, id="CM-CONV-2", origin="agent")
    retry = make_finding(line=9, id="CM-CONV-1", origin="agent")
    for f in (first, other, retry):
        h.append_agent_finding(f)
    assert h.read_agent_findings() == [retry, other]


def new_run(tmp_path):
    return RunStore(tmp_path).create_run(make_info())


FINDING = make_finding()


def test_read_findings_ignores_a_torn_last_line(tmp_path):
    run = new_run(tmp_path)
    run.append_findings([FINDING])
    with open(run.dir / "findings.jsonl", "a", encoding="utf-8", newline="\n") as fh:
        fh.write('{"id": "CM-COV-')  # no newline: the engine is mid-write
    assert [f.id for f in run.read_findings()] == [FINDING.id]


def test_write_info_retries_a_sharing_violation(tmp_path, monkeypatch):
    run = new_run(tmp_path)
    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) < 3:
            raise PermissionError(13, "being read")
        real(src, dst)

    monkeypatch.setattr("codemate.store.os.replace", flaky)
    monkeypatch.setattr("codemate.store.time.sleep", lambda s: None)
    run.write_info(run.read_info())
    assert len(calls) == 3


def test_read_json_retries_a_sharing_violation(tmp_path, monkeypatch):
    run = new_run(tmp_path)
    real, calls = Path.read_text, []

    def flaky(self, *a, **kw):
        calls.append(self)
        if len(calls) < 2:
            raise PermissionError(13, "being replaced")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", flaky)
    monkeypatch.setattr("codemate.store.time.sleep", lambda s: None)
    assert run.read_info().id == run.dir.name


def test_dismissed_round_trip(tmp_path):
    run = new_run(tmp_path)
    items = [Dismissed("CM-MUT", "src/a.tsx", 3, "class-string mutant", '`"h-4"` → `""`', "stryker"),
             Dismissed("CM-MUT", "src/a.tsx", 9, "class-string mutant", '`"flex"` → `""`', "stryker")]
    run.append_dismissed(items)
    assert run.read_dismissed() == items


def test_heartbeat_round_trip(tmp_path):
    run = new_run(tmp_path)
    assert run.read_heartbeat() is None
    run.write_heartbeat(1765262400.25)
    assert run.read_heartbeat() == 1765262400.25


def test_read_findings_ignores_a_tail_torn_inside_a_multibyte_character(tmp_path):
    run = new_run(tmp_path)
    run.append_findings([FINDING])
    with open(run.dir / "findings.jsonl", "ab") as fh:
        fh.write(b'{"title": "caf' + "é".encode()[:1])
    assert [f.id for f in run.read_findings()] == [FINDING.id]
