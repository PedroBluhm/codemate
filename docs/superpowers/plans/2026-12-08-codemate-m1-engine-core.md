# Codemate M1 — Engine Core and Tools-Only Report — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `codemate` Python CLI that reviews a TypeScript or Python repo's changed files (or the whole repo) with the complexity, smell, coverage and lint phases, and writes a per-issue report in Markdown and HTML. It also provides the commands and the agent definition that let a Claude Code agent judge each finding and add *Why* and *Fix*.

**Architecture:** One engine process discovers the change scope from git, finds project roots and their test runners, runs coverage one test file at a time (producing the coverage union and the test map), then runs the other tool phases in parallel. Each phase appends findings to an append-only `findings.jsonl` in a per-run directory under `<target>/.codemate/`. Rendering merges those findings with the agent's `annotations.jsonl` into `report.md` and a self-contained `report.html`. The engine never calls an LLM; the agent works only through CLI commands.

**Tech Stack:** Python ≥ 3.11 (`argparse`, `tomllib`, `concurrent.futures`, `subprocess`), `lizard`, `jinja2`; pytest. External tools run as processes: `git`, `npx jscpd@4`, and the target's own `eslint`, `vitest`/`jest`/`node --test`, `ruff`, `pytest` + `pytest-cov`.

**Spec:** `docs/superpowers/specs/2026-12-08-codemate-design.md`

## Milestones

The spec splits into six plans. Each ships working software. This document is **M1**; the others get their own plan when their turn comes.

| # | Plan | Delivers | Spec |
|---|---|---|---|
| **M1** | **Engine core + tools-only report** (this plan) | scope, roots, coverage + test map, phases 0 / 3 (tools) / 4, report, agent commands, agent definition | §2, §5, §6.0, §6.1, §6.4, §6.5, §7–§12 |
| M2 | Mutation pipeline, TypeScript (Vitest/Jest runners) | batches from the test map, parallel sandboxes, streaming, `--detach`/`status`/`findings --wait`, noise filter, `CM-MUT`, no-coverage folding, `CODEMATE_WORKER`, `[mutation] parallel`, Phase 2 in the agent | §6.2, §6.3, §9 |
| M3 | `node:test` Stryker runner plugin | one live test process per batch for `node:test`, `command`-runner slow mode, Playwright preload, built-before-test projects (turnwell) | §6.2, §13.1, §13.3 |
| M4 | Python mutation | mutmut 3, Linux container on Windows | §6.2, §11, §13.2 |
| M5 | Calibration | `codemate calibrate`, Taguchi L9 | §6.2.1 |
| M6 | Phase 5 | telemetry-checker contract, agent N+1 steps | §6.6 (depends on the telemetry-checker proxy design) |

## Global Constraints

- Python **≥ 3.11**. Runtime dependencies: **`lizard`, `jinja2` only**. Dev extras: `pytest`, `pytest-cov`, `ruff`.
- Codemate writes **only under `<target>/.codemate/`**. It never touches source, config, `package.json`, `pyproject.toml` or lockfiles.
- No language assumptions outside `src/codemate/adapters/` and the runner detection in `src/codemate/scope/roots.py`.
- Exit codes: **0** whenever a command completes, whatever it found; **2** for usage, config or scope errors (message on stderr); **1** for unexpected internal errors.
- Every path stored in a run file is **repo-relative with `/` separators**, on Windows too.
- Runs on **Windows 10 and Linux**.
- A phase that can't run is recorded **`skipped` with a reason**; a phase that crashes is recorded **`failed` with a reason**. Either way the other phases still run.
- The engine **never calls an LLM**.
- Defaults (spec §10): `base = "main"`; `ccn_medium = 10`, `ccn_high = 20`, `nloc = 50`, `params = 5`, `duplication_min_tokens = 50`; `max_annotations = 150`; conventions paths `["CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "docs/conventions/**"]`. **Plan decision:** `function_coverage = 80` (the spec says "configurable" without a value).
- Rules (spec §6):

  | Rule | Phase | Default severity |
  |---|---|---|
  | `CM-CPLX` | 0 | medium if CCN > 10, high if CCN > 20 |
  | `CM-MUT` | 1 | high on changed lines, medium elsewhere (M2) |
  | `CM-LONG` | 3 | low (NLOC > 50) |
  | `CM-PARAMS` | 3 | low (params > 5) |
  | `CM-DUP` | 3 | medium |
  | `CM-SMELL-AI` | 3 | set by agent (default medium) |
  | `CM-COV` | 4 | medium |
  | `CM-LINT` | 4 | ESLint error → medium, warning → low; ruff → medium |
  | `CM-CONV` | 4 | medium |
  | `CM-N1` | 5 | high (M6) |
  | `CM-QCOUNT` | 5 | medium (M6) |
  | `CM-N1-SUSPECT` | 5 | low |

  Agent-originated rules: `CM-SMELL-AI`, `CM-CONV`, `CM-N1-SUSPECT`.
- `report.html` is a **single file**: inline CSS, no `<link>`, no external `src`/`href`, no network requests.
- Findings ordering everywhere: scope (`changed_lines`, `changed_file`, `unchanged`), then severity (`high`, `medium`, `low`), then file, then line.

## Review Focus

1. **Base ref missing** (a repo whose default branch is `master`, or no `main`) → exit 2 with `base ref 'main' not found; pass --base`. Test in Task 5.
2. **Tool output with absolute Windows paths or backslashes** (ESLint `filePath`, LCOV `SF:`) → stored repo-relative with `/`; entries outside the repo dropped. Tests in Tasks 9 and 12.
3. **A file deleted on the branch** → not analyzed, no crash. Test in Task 5.
4. **Target's tests fail, or its runner or coverage provider is missing** → coverage `failed`/`skipped` with a reason; complexity, duplication and lint still run, and the report lists the gap. Test in Task 14.
5. **Monorepo with a TypeScript root and a Python root in one diff** → both analyzed, each with its own runner. Test in Task 6.

## File Structure

```
codemate/
  pyproject.toml                      package, deps, `codemate` script, pytest markers
  README.md                           install + command reference (Task 16)
  src/codemate/
    __init__.py                       __version__
    cli.py                            argparse entry point and subcommand handlers
    model.py                          Finding / Location / Evidence / Annotation / RunInfo / PhaseStatus, rule registry, ids, ordering
    store.py                          run directory: run.json, findings.jsonl, annotations.jsonl, LATEST, json side files
    config.py                         codemate.toml + env + CLI precedence
    scope/git.py                      ChangeSet from git (changed lines, untracked, deletions, --all)
    scope/roots.py                    project roots, language, test runner, ignore globs
    exec.py                           CommandExecutor protocol + SubprocessExecutor
    phases/base.py                    PhaseContext, PhaseOutcome
    phases/lizard_metrics.py          CM-CPLX (phase 0), CM-LONG / CM-PARAMS (phase 3)
    phases/duplication.py             CM-DUP via jscpd
    phases/lint.py                    CM-LINT via the project's ESLint / ruff
    coverage/lcov.py                  LCOV parsing and union
    coverage/findings.py              CM-COV from coverage + changes
    coverage/runner.py                per-test-file coverage runs, test map, cache
    adapters/__init__.py              LanguageAdapter protocol + registry
    adapters/typescript.py            vitest / jest / node:test commands, test-file globs
    adapters/python.py                pytest commands, interpreter discovery, test-file globs
    review.py                         orchestration of `codemate review`
    bundle.py                         `codemate show` context bundle
    render/report.py                  view model + rendering
    render/templates/report.md.j2
    render/templates/report.html.j2
  tests/
    helpers.py                        make_repo(), make_fixture_repo(), FakeExecutor
    data/                             recorded tool outputs (jscpd, eslint, ruff, lcov)
    golden/report.md                  golden Markdown report
    fixtures/py-pytest/{base,head}/   Python fixture project (Task 10)
    fixtures/ts-vitest/{base,head}/   TypeScript fixture project (Task 11)
    test_*.py
D:\Dev\agents-skills\agents\codemate.md   agent definition (Task 16; that folder is not a git repo)
```

---

### Task 1: Package skeleton and CLI entry point

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `src/codemate/__init__.py`, `src/codemate/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Produces: `codemate.cli.main(argv: list[str] | None = None) -> int`; console script `codemate = "codemate.cli:main"`; subcommands registered (handlers may raise `NotImplementedError` until their task): `review`, `findings`, `show`, `annotate`, `add-finding`, `render`.

- [ ] **Step 1: Write `pyproject.toml`** — hatchling build (same shape as telemetry-checker's), `name = "codemate"`, `version = "0.1.0"`, `requires-python = ">=3.11"`, `dependencies = ["lizard>=1.17", "jinja2>=3.1"]`, `[project.optional-dependencies] dev = ["pytest>=8", "pytest-cov>=5", "ruff>=0.6"]`, `[project.scripts] codemate = "codemate.cli:main"`, package data includes `render/templates/*.j2`, `[tool.pytest.ini_options] testpaths = ["tests"]`, `markers = ["slow: runs real external tools"]`. `.gitignore`: `.venv/`, `__pycache__/`, `.codemate/`, `tests/.cache/`, `*.egg-info/`.

- [ ] **Step 2: Create the venv and install** — `python -m venv .venv`, then `.venv\Scripts\pip install -e ".[dev]"` (Linux: `.venv/bin/pip`). Expected: installs without error.

- [ ] **Step 3: Write the failing tests**

```python
def test_version_flag_prints_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "0.1.0" in capsys.readouterr().out

def test_unknown_command_exits_2():
    with pytest.raises(SystemExit) as exc:
        main(["nope"])
    assert exc.value.code == 2
```

- [ ] **Step 4: Run to verify they fail** — `pytest tests/test_cli.py -v`. Expected: FAIL (`ImportError` / no `main`).

- [ ] **Step 5: Implement `main(argv)` in `cli.py`** with argparse, `--version`, and the six subparsers.

- [ ] **Step 6: Run to verify they pass** — `pytest tests/test_cli.py -v`. Expected: PASS.

- [ ] **Step 7: Commit** — `git add pyproject.toml .gitignore src tests docs && git commit -m "feat: package skeleton and codemate CLI entry point"` (`docs/` carries the design spec and this plan into history).

---

### Task 2: Findings model and rule registry

**Files:**
- Create: `src/codemate/model.py`
- Test: `tests/test_model.py`

**Interfaces:**
- Produces:
  - `class Severity(StrEnum): HIGH = "high"; MEDIUM = "medium"; LOW = "low"`
  - `class Scope(StrEnum): CHANGED_LINES = "changed_lines"; CHANGED_FILE = "changed_file"; UNCHANGED = "unchanged"`
  - `@dataclass(frozen=True) Location(file: str, start_line: int, end_line: int, function: str | None = None)`
  - `@dataclass(frozen=True) Evidence(tool: str, raw_ref: str | None, details: dict[str, Any])`
  - `@dataclass(frozen=True) Finding(id: str, phase: int, rule: str, severity: Severity, language: str | None, location: Location, scope: Scope, title: str, message: str, evidence: Evidence, origin: Literal["tool", "agent"] = "tool")` with `to_dict() -> dict` / `from_dict(d) -> Finding`
  - `@dataclass(frozen=True) Annotation(finding_id: str, verdict: Literal["relevant", "noise"], why: str, fix: str | None, severity_override: Severity | None = None, location_override: Location | None = None, author: str = "agent", created_at: str = "")` with `to_dict` / `from_dict`
  - `@dataclass PhaseStatus(phase: int, root: str | None, tool: str, status: Literal["pending", "running", "ran", "skipped", "failed"], reason: str | None = None, tool_version: str | None = None, duration_s: float | None = None)`
  - `@dataclass RunInfo(id: str, state: Literal["running", "ended"], mode: Literal["changed", "all"], base_ref: str, base_sha: str, head_sha: str, dirty: bool, roots: list[dict], phases: list[PhaseStatus])` with `to_dict` / `from_dict`
  - `@dataclass(frozen=True) RuleSpec(phase: int, default_severity: Severity, label: str)`; `RULES: dict[str, RuleSpec]` holding the 12 rules from Global Constraints (label e.g. `"Cyclomatic complexity"`, `"Surviving mutant"`, `"Duplicated code"`, `"Uncovered changed lines"`); `AGENT_RULES: frozenset[str]`
  - `PHASE_TITLES: dict[int, str]` = `{0: "Cyclomatic complexity", 1: "Mutation testing", 2: "Relevant mutants", 3: "Bad smells", 4: "Coverage and good practices", 5: "N+1 queries"}`
  - `finding_id(rule: str, file: str, anchor: int, key: str) -> str` → `f"{rule}-{sha1(f'{rule}|{file}|{anchor}|{key}').hexdigest()[:8]}"`
  - `sort_key(f: Finding) -> tuple` per the Global Constraints ordering

- [ ] **Step 1: Write the failing tests**

```python
def test_finding_id_is_stable_and_prefixed():
    a = finding_id("CM-CPLX", "src/a.ts", 10, "invoice")
    assert a == finding_id("CM-CPLX", "src/a.ts", 10, "invoice")
    assert a.startswith("CM-CPLX-") and len(a) == len("CM-CPLX-") + 8
    assert a != finding_id("CM-CPLX", "src/a.ts", 11, "invoice")

def test_finding_round_trips_through_dict():
    f = make_finding(rule="CM-DUP", severity=Severity.MEDIUM)   # local helper in the test module
    assert Finding.from_dict(f.to_dict()) == f

def test_sort_key_orders_scope_then_severity_then_file_then_line():
    fs = [make_finding(scope=Scope.CHANGED_FILE, severity=Severity.HIGH, file="a", line=1),
          make_finding(scope=Scope.CHANGED_LINES, severity=Severity.LOW, file="z", line=9),
          make_finding(scope=Scope.CHANGED_LINES, severity=Severity.HIGH, file="b", line=5),
          make_finding(scope=Scope.CHANGED_LINES, severity=Severity.HIGH, file="b", line=2)]
    ordered = sorted(fs, key=sort_key)
    assert [(f.location.file, f.location.start_line) for f in ordered] == [("b", 2), ("b", 5), ("z", 9), ("a", 1)]

def test_rules_registry_matches_spec():
    assert RULES["CM-CPLX"].phase == 0 and RULES["CM-MUT"].phase == 1
    assert {r for r, s in RULES.items() if s.phase == 3} == {"CM-LONG", "CM-PARAMS", "CM-DUP", "CM-SMELL-AI"}
    assert AGENT_RULES == {"CM-SMELL-AI", "CM-CONV", "CM-N1-SUSPECT"}
```

- [ ] **Step 2: Run to verify they fail** — `pytest tests/test_model.py -v`. Expected: FAIL (`ImportError`).
- [ ] **Step 3: Implement `model.py`** with the types above. Enums serialize as their string values.
- [ ] **Step 4: Run to verify they pass** — `pytest tests/test_model.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** — `feat: findings model, rule registry and stable ids`

---

### Task 3: Run store

**Files:**
- Create: `src/codemate/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: Task 2 types.
- Produces:
  - `class RunNotFound(Exception)`
  - `class RunStore(repo: Path)`: `.root -> Path` (`repo/.codemate`); `create_run(info: RunInfo) -> RunHandle` (creates `runs/<id>/`, `raw/`, writes `run.json`, writes the id into `runs/LATEST`); `resolve(run_id: str = "latest") -> RunHandle` (raises `RunNotFound`); `new_run_id(now: datetime) -> str` → `now.strftime("%Y-%m-%dT%H-%M-%SZ")`, suffixed `-2`, `-3`… when the directory exists.
  - `class RunHandle(dir: Path)`: `write_info(info: RunInfo)`, `read_info() -> RunInfo`, `update_phase(status: PhaseStatus)` (replaces the entry with the same `(phase, root, tool)`, thread-safe), `append_findings(findings: Iterable[Finding])`, `read_findings() -> list[Finding]`, `append_annotation(a: Annotation)`, `append_agent_finding(f: Finding)`, `read_annotations() -> dict[str, Annotation]` (later line for the same id wins), `read_agent_findings() -> list[Finding]`, `write_json(name: str, obj: Any)`, `read_json(name: str) -> Any`, `raw_dir(*parts: str) -> Path` (created on demand).
  - File formats: `findings.jsonl` = one `Finding.to_dict()` per line. `annotations.jsonl` = one object per line with `"kind": "annotation"` (an `Annotation.to_dict()`) or `"kind": "finding"` (an agent `Finding.to_dict()`).
  - Writes are serialized with a lock per handle; each append writes whole lines and flushes. A written line is never rewritten.

- [ ] **Step 1: Write the failing tests**

```python
def test_create_run_writes_info_and_latest(tmp_path):
    store = RunStore(tmp_path)
    h = store.create_run(make_info(id="2026-12-08T10-00-00Z"))
    assert (tmp_path / ".codemate/runs/LATEST").read_text().strip() == "2026-12-08T10-00-00Z"
    assert store.resolve("latest").read_info().id == "2026-12-08T10-00-00Z"

def test_findings_file_is_append_only(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    h.append_findings([make_finding(line=1)])
    first = (h.dir / "findings.jsonl").read_bytes()
    h.append_findings([make_finding(line=2)])
    assert (h.dir / "findings.jsonl").read_bytes().startswith(first)
    assert len(h.read_findings()) == 2

def test_concurrent_appends_do_not_interleave(tmp_path):
    h = RunStore(tmp_path).create_run(make_info())
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: h.append_findings([make_finding(line=n) for n in range(50)]), range(8)))
    assert len(h.read_findings()) == 400

def test_later_annotation_for_same_finding_wins(tmp_path): ...
    # append relevant then noise for "CM-DUP-1"; read_annotations()["CM-DUP-1"].verdict == "noise"

def test_agent_findings_are_separate_from_tool_findings(tmp_path): ...
    # append_agent_finding(origin="agent"); read_findings() == []; read_agent_findings()[0].origin == "agent"

def test_resolve_unknown_run_raises(tmp_path):
    with pytest.raises(RunNotFound):
        RunStore(tmp_path).resolve("nope")

def test_update_phase_replaces_matching_entry(tmp_path): ...
    # update_phase(PhaseStatus(0, "", "lizard", "running")) then (..., "ran"); read_info().phases has one entry, status "ran"
```

- [ ] **Step 2: Run to verify they fail** — `pytest tests/test_store.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `store.py`.**
- [ ] **Step 4: Run to verify they pass.** Expected: PASS.
- [ ] **Step 5: Commit** — `feat: run store with append-only findings and annotations`

---

### Task 4: Configuration

**Files:**
- Create: `src/codemate/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `class ConfigError(Exception)`
  - `@dataclass Thresholds(ccn_medium=10, ccn_high=20, nloc=50, params=5, duplication_min_tokens=50, function_coverage=80)`
  - `@dataclass TestOverride(command: str | None = None, build: str | None = None, files: list[str] | None = None, python: str | None = None)`
  - `@dataclass MutationConfig(parallel: bool = True, browser: bool = False)`
  - `@dataclass NPlusOneConfig(command: str | None = None, report: str | None = None)` (read now, used in M6)
  - `@dataclass Config(base="main", ignore: list[str] = [], phases_enabled: set[int] = {0,1,2,3,4,5}, thresholds: Thresholds, tests: dict[str, TestOverride] = {}, conventions_paths: list[str] = [the four defaults], max_annotations=150, mutation: MutationConfig, nplusone: NPlusOneConfig, jobs: int | None = None)`
  - `load_config(repo: Path, cli: Mapping[str, Any], env: Mapping[str, str]) -> Config`
- TOML → field mapping: top-level `base`, `ignore`, `jobs`; `[phases] enabled` → `phases_enabled`; `[thresholds]` → `thresholds`; `[tests]` → `tests`; `[conventions] paths` → `conventions_paths`; `[agent] max_annotations` → `max_annotations`; `[mutation]` → `mutation`; `[nplusone]` → `nplusone`.
- Precedence: **CLI > env > `codemate.toml` > defaults**. Env names: `CODEMATE_BASE`, `CODEMATE_JOBS`, and `CODEMATE_<SECTION>_<KEY>` for scalar keys in a section (`CODEMATE_THRESHOLDS_CCN_MEDIUM`, `CODEMATE_AGENT_MAX_ANNOTATIONS`, `CODEMATE_MUTATION_PARALLEL`). Ints parse as ints, `true`/`false` as booleans. CLI keys: `base`, `jobs`, `phases` (set of ints).
- File: `<repo>/codemate.toml` as in spec §10. `[tests]` keys are root paths (`""` or `"."` for the repo root) mapping to `TestOverride` tables. **Plan extension:** `TestOverride` also takes `build` (command run once before tests), `files` (test-file globs) and `python` (interpreter path). Unknown keys → `ConfigError` naming the key.

- [ ] **Step 1: Write the failing tests**

```python
def test_defaults_match_spec(tmp_path):
    c = load_config(tmp_path, {}, {})
    assert c.base == "main" and c.max_annotations == 150
    assert (c.thresholds.ccn_medium, c.thresholds.ccn_high, c.thresholds.nloc, c.thresholds.params,
            c.thresholds.duplication_min_tokens, c.thresholds.function_coverage) == (10, 20, 50, 5, 50, 80)
    assert c.conventions_paths == ["CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "docs/conventions/**"]
    assert c.mutation.parallel is True

def test_file_then_env_then_cli_precedence(tmp_path):
    (tmp_path / "codemate.toml").write_text('base = "develop"\n[thresholds]\nccn_medium = 12\n')
    assert load_config(tmp_path, {}, {}).thresholds.ccn_medium == 12
    c = load_config(tmp_path, {"base": "trunk"}, {"CODEMATE_THRESHOLDS_CCN_MEDIUM": "14", "CODEMATE_BASE": "env"})
    assert c.thresholds.ccn_medium == 14 and c.base == "trunk"

def test_tests_overrides_by_root(tmp_path):
    (tmp_path / "codemate.toml").write_text('[tests]\n"apps/api" = { command = "pnpm vitest run", build = "pnpm build" }\n')
    assert load_config(tmp_path, {}, {}).tests["apps/api"].build == "pnpm build"

def test_invalid_toml_raises_config_error(tmp_path): ...
def test_unknown_key_raises_config_error_naming_it(tmp_path): ...   # [thresholds] ccn = 3 → "thresholds.ccn"
```

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Implement `config.py`.**
- [ ] **Step 4: Run to verify they pass.** Expected: PASS.
- [ ] **Step 5: Commit** — `feat: codemate.toml configuration with env and CLI precedence`

---

### Task 5: Change scope from git

**Files:**
- Create: `src/codemate/scope/__init__.py`, `src/codemate/scope/git.py`, `tests/helpers.py`
- Test: `tests/test_git_scope.py`

**Interfaces:**
- Produces:
  - `class ScopeError(Exception)`
  - `@dataclass ChangeSet(mode: Literal["changed", "all"], base_ref: str, base_sha: str, head_sha: str, dirty: bool, files: list[str], changed_lines: dict[str, set[int]])`. `files` = files to analyze (changed mode: changed + untracked, minus deleted; all mode: every tracked + untracked file). `changed_lines` holds only files with changes, in both modes. `to_dict()` / `from_dict()` (sets ↔ sorted lists).
  - `collect_changes(repo: Path, base_ref: str, all_files: bool) -> ChangeSet`
  - `classify(loc: Location, changes: ChangeSet) -> Scope`: `CHANGED_LINES` if any line in `start_line..end_line` is changed; `CHANGED_FILE` if the file has changes; otherwise `UNCHANGED`.
  - `tests/helpers.py`: `make_repo(tmp_path: Path, base: dict[str, str], head: dict[str, str | None] | None = None, dirty: dict[str, str | None] | None = None, untracked: dict[str, str] | None = None, branch: str = "main") -> Path`. It creates a repo on `branch`, commits `base`, checks out `feature`, applies `head` (`None` deletes the file) and commits, then applies `dirty` without committing and writes `untracked`.
- Git commands: `git rev-parse --verify --quiet <base>^{commit}` (missing → `ScopeError("base ref 'main' not found; pass --base")`), `git merge-base <base> HEAD`, `git rev-parse HEAD`, `git diff -U0 --no-color --no-ext-diff -M <merge-base>` (working tree vs merge-base, so committed and uncommitted edits both count), `git ls-files --others --exclude-standard`, `git ls-files` (all mode), `git status --porcelain` (dirty). Not a repo → `ScopeError("not a git repository: <path>")`.
- Hunk rule: from `@@ -a,b +c,d @@`, lines `c .. c+d-1` are changed. A pure deletion (`d == 0`) marks lines `c` and `c+1`. Untracked files: every line changed. Renames use the new path.

- [ ] **Step 1: Write the failing tests**

```python
def test_committed_and_uncommitted_edits_are_both_changed(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": lines(10)}, head={"a.py": edit(lines(10), 3)}, dirty={"a.py": edit(edit(lines(10), 3), 7)})
    cs = collect_changes(repo, "main", all_files=False)
    assert cs.changed_lines["a.py"] == {3, 7} and cs.dirty is True

def test_untracked_file_counts_every_line(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": "x\n"}, untracked={"new.py": "1\n2\n3\n"})
    assert collect_changes(repo, "main", False).changed_lines["new.py"] == {1, 2, 3}

def test_deleted_file_is_not_analyzed(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": "x\n", "b.py": "y\n"}, head={"b.py": None})
    cs = collect_changes(repo, "main", False)
    assert "b.py" not in cs.files and "b.py" not in cs.changed_lines

def test_pure_deletion_marks_surrounding_lines(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": lines(10)}, head={"a.py": drop(lines(10), 5, 6)})
    assert collect_changes(repo, "main", False).changed_lines["a.py"] == {4, 5}

def test_all_mode_lists_every_file_and_keeps_changed_lines(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": lines(3), "b.py": lines(3)}, head={"a.py": edit(lines(3), 2)})
    cs = collect_changes(repo, "main", all_files=True)
    assert set(cs.files) == {"a.py", "b.py"} and cs.changed_lines == {"a.py": {2}}

def test_missing_base_ref_raises_scope_error(tmp_path):
    repo = make_repo(tmp_path, base={"a.py": "x\n"}, branch="master")
    with pytest.raises(ScopeError, match="base ref 'main' not found; pass --base"):
        collect_changes(repo, "main", False)

def test_classify_scope():
    cs = ChangeSet("changed", "main", "b", "h", False, ["a.py"], {"a.py": {5}})
    assert classify(Location("a.py", 4, 6), cs) is Scope.CHANGED_LINES
    assert classify(Location("a.py", 7, 9), cs) is Scope.CHANGED_FILE
    assert classify(Location("z.py", 1, 1), cs) is Scope.UNCHANGED
```

`lines(n)`, `edit(text, line)` and `drop(text, from, to)` are small string helpers in `tests/helpers.py`.

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Implement `scope/git.py` and the helpers.**
- [ ] **Step 4: Run to verify they pass.** Expected: PASS.
- [ ] **Step 5: Commit** — `feat: change scope from git diff against the merge-base`

---

### Task 6: Project roots and test-runner detection

**Files:**
- Create: `src/codemate/scope/roots.py`
- Test: `tests/test_roots.py`

**Interfaces:**
- Consumes: `Config.ignore`, `Config.tests` (Task 4).
- Produces:
  - `@dataclass(frozen=True) ProjectRoot(path: str, language: Literal["typescript", "python"], test_runner: Literal["vitest", "jest", "node", "pytest"])`. `path` is repo-relative, `""` for the repo root.
  - `@dataclass RootFiles(root: ProjectRoot, files: list[str])`
  - `@dataclass RootsResult(roots: list[RootFiles], orphans: list[str])`
  - `language_of(path: str) -> Literal["typescript", "python"] | None`: `.ts .tsx .js .jsx .mjs .cjs` → typescript (the JS ecosystem shares Stryker, ESLint, jscpd); `.py` → python; anything else → `None` (not analyzed).
  - `find_roots(repo: Path, files: Iterable[str], ignore: Sequence[str]) -> RootsResult`. A file's root is the nearest ancestor directory holding `package.json` (typescript) or `pyproject.toml` / `setup.cfg` / `setup.py` (python). Files matching `ignore` globs, or under `node_modules/`, `.venv/`, `dist/`, `.codemate/`, are dropped. Files with a language but no manifest go to `orphans`.
  - Runner detection for typescript roots: `vitest` if `vitest` is in that `package.json`'s `dependencies`/`devDependencies`, else `jest` if `jest` is, else `node`. Python roots: `pytest`.

- [ ] **Step 1: Write the failing tests**

```python
def test_monorepo_with_ts_and_python_roots(tmp_path):
    write(tmp_path, {"apps/api/package.json": '{"devDependencies": {"vitest": "^2"}}',
                     "services/py/pyproject.toml": "[project]\nname='p'\n"})
    r = find_roots(tmp_path, ["apps/api/src/a.ts", "services/py/pkg/m.py", "README.md"], [])
    assert {(rf.root.path, rf.root.language, rf.root.test_runner) for rf in r.roots} == {
        ("apps/api", "typescript", "vitest"), ("services/py", "python", "pytest")}

def test_runner_falls_back_jest_then_node(tmp_path): ...
def test_ignore_globs_and_build_dirs_are_dropped(tmp_path): ...   # "**/generated/**", "**/*.d.ts", dist/x.js
def test_file_without_manifest_is_an_orphan(tmp_path): ...
def test_language_of():
    assert language_of("a/b.tsx") == "typescript" and language_of("m.py") == "python" and language_of("x.md") is None
```

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Implement `scope/roots.py`.**
- [ ] **Step 4: Run to verify they pass.** Expected: PASS.
- [ ] **Step 5: Commit** — `feat: project roots, languages and test-runner detection`

---

### Task 7: Command executor and phase base types

**Files:**
- Create: `src/codemate/exec.py`, `src/codemate/phases/__init__.py`, `src/codemate/phases/base.py`
- Modify: `tests/helpers.py` (add `FakeExecutor`)
- Test: `tests/test_exec.py`

**Interfaces:**
- Produces:
  - `@dataclass CompletedCommand(returncode: int, stdout: str, stderr: str, duration_s: float)`
  - `class CommandExecutor(Protocol): def run(self, cmd: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None, timeout: float | None = None) -> CompletedCommand`
  - `class SubprocessExecutor`: resolves `cmd[0]` with `shutil.which` (so `npx` finds `npx.cmd` on Windows), merges `env` over `os.environ`, decodes output as UTF-8 with `errors="replace"`. Executable not found → `returncode 127` and the reason in `stderr`. Timeout → kills the process and returns `124`. It never raises for these.
  - `@dataclass PhaseContext(repo: Path, run: RunHandle, config: Config, changes: ChangeSet, executor: CommandExecutor, jobs: int)`
  - `@dataclass PhaseOutcome(status: PhaseStatus, findings: list[Finding])`
  - `tests/helpers.py`: `FakeExecutor(rules: list[tuple[Callable[[list[str]], bool], Callable[[list[str], Path], CompletedCommand]]])` records `calls: list[list[str]]` and the peak number of concurrent calls in `max_concurrency`. It returns 127 when no rule matches.

- [ ] **Step 1: Write the failing tests**

```python
def test_runs_command_and_captures_output(tmp_path):
    r = SubprocessExecutor().run([sys.executable, "-c", "print('hi')"], tmp_path)
    assert r.returncode == 0 and r.stdout.strip() == "hi" and r.duration_s >= 0

def test_missing_executable_returns_127(tmp_path):
    assert SubprocessExecutor().run(["definitely-not-a-tool-xyz"], tmp_path).returncode == 127

def test_timeout_returns_124(tmp_path):
    r = SubprocessExecutor().run([sys.executable, "-c", "import time; time.sleep(5)"], tmp_path, timeout=0.5)
    assert r.returncode == 124
```

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Implement `exec.py`, `phases/base.py` and `FakeExecutor`.**
- [ ] **Step 4: Run to verify they pass.** Expected: PASS.
- [ ] **Step 5: Commit** — `feat: command executor and phase context`

---

### Task 8: Complexity, long functions and parameters (lizard)

**Files:**
- Create: `src/codemate/phases/lizard_metrics.py`
- Test: `tests/test_lizard_metrics.py`

**Interfaces:**
- Consumes: `PhaseContext`, `classify`, `finding_id`, `Thresholds`.
- Produces:
  - `@dataclass(frozen=True) FunctionMetrics(name: str, start_line: int, end_line: int, ccn: int, nloc: int, params: int)`
  - `analyze_functions(repo: Path, files: Sequence[str]) -> dict[str, list[FunctionMetrics]]`, using lizard's Python API (`lizard.analyze_file`). Coverage `--all` mode reuses it (Task 9).
  - `lizard_findings(metrics: dict[str, list[FunctionMetrics]], changes: ChangeSet, t: Thresholds, language: str) -> tuple[list[Finding], list[Finding]]`. It returns (phase-0 findings, phase-3 findings). In `changed` mode, only functions overlapping a changed line are reported; in `all` mode, every function.
  - `run_lizard(ctx: PhaseContext, rf: RootFiles) -> list[PhaseOutcome]`: two outcomes, `PhaseStatus(0, root, "lizard", …)` and `PhaseStatus(3, root, "lizard", …)`, with `tool_version = lizard.version`.
- Finding content:
  - `CM-CPLX`: `title = f"Cyclomatic complexity {ccn} in `{name}`"`, `message = f"CCN {ccn} > {t.ccn_medium}"`. Severity: high if `ccn > t.ccn_high`, medium if `ccn > t.ccn_medium`.
  - `CM-LONG`: when `nloc > t.nloc`.
  - `CM-PARAMS`: when `params > t.params`.
  - Each finding: `id = finding_id(rule, file, start_line, name)`, `evidence.details = {"ccn", "nloc", "params"}`, `location = Location(file, start_line, end_line, name)`.

- [ ] **Step 1: Write the failing tests** (sources written to `tmp_path`; `changes` built by hand)

```python
def test_ccn_over_10_is_medium_and_over_20_is_high(tmp_path):
    write(tmp_path, {"m.py": branchy("f", 11) + branchy("g", 21)})   # helper: function with N-1 ifs → CCN N
    p0, _ = lizard_findings(analyze_functions(tmp_path, ["m.py"]), all_mode(["m.py"]), Thresholds(), "python")
    assert {(f.location.function, f.severity) for f in p0} == {("f", Severity.MEDIUM), ("g", Severity.HIGH)}

def test_changed_mode_reports_only_functions_touching_changed_lines(tmp_path): ...
def test_long_function_and_many_params_are_low_phase_3(tmp_path): ...
def test_typescript_and_tsx_are_analyzed(tmp_path): ...
```

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Check lizard on `.tsx`** — `python -c "import lizard; print(lizard.analyze_file('<sample>.tsx').function_list)"` on a small component. If lizard returns its functions, keep `test_typescript_and_tsx_are_analyzed` as written. If not, change that test to assert that `.tsx` files are left out and named in the phase-0 status `reason` (`"lizard cannot parse: <files>"`), and implement that.
- [ ] **Step 4: Implement `lizard_metrics.py`.**
- [ ] **Step 5: Run to verify they pass.** Expected: PASS.
- [ ] **Step 6: Commit** — `feat: complexity, long-function and parameter findings via lizard`

---

### Task 9: LCOV parsing and coverage findings

**Files:**
- Create: `src/codemate/coverage/__init__.py`, `src/codemate/coverage/lcov.py`, `src/codemate/coverage/findings.py`
- Test: `tests/test_lcov.py`, `tests/test_coverage_findings.py`

**Interfaces:**
- Consumes: `FunctionMetrics` (Task 8), `ChangeSet`, `classify`, `finding_id`.
- Produces:
  - `LineHits = dict[int, int]`; `CoverageMap = dict[str, LineHits]`
  - `parse_lcov(text: str, repo: Path, cwd: Path) -> CoverageMap`: reads `SF:` and `DA:<line>,<hits>`. A relative `SF:` resolves against `cwd`. Paths become repo-relative `/`; files outside `repo` are dropped.
  - `union(maps: Iterable[CoverageMap]) -> CoverageMap`: sums hits.
  - `uncovered_blocks(hits: LineHits, changed: set[int]) -> list[tuple[int, int]]`: maximal runs of changed lines with 0 hits. Lines absent from `hits` (not instrumented) don't break a run; a covered instrumented line does.
  - `coverage_findings(cov: CoverageMap, changes: ChangeSet, source_files: Sequence[str], functions: dict[str, list[FunctionMetrics]], t: Thresholds, language: str) -> list[Finding]`:
    - **changed mode:** one `CM-COV` per uncovered block. `title = f"Uncovered changed lines {a}–{b}"`, `id = finding_id("CM-COV", file, a, f"{a}-{b}")`, `details = {"lines": [a, b]}`.
    - A changed source file **absent from the LCOV** gets one `CM-COV` spanning its changed lines (min..max): `title = "No test loads this file"`.
    - **all mode:** one `CM-COV` per function whose line coverage is below `t.function_coverage` percent. `title = f"`{name}` is {pct}% covered"`.
    - `source_files` excludes test files; the caller passes the root's non-test files.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_lcov_normalizes_absolute_windows_paths(tmp_path):
    text = f"SF:{tmp_path}\\src\\a.ts\nDA:1,3\nDA:2,0\nend_of_record\n"
    assert parse_lcov(text, tmp_path, tmp_path) == {"src/a.ts": {1: 3, 2: 0}}

def test_parse_lcov_drops_files_outside_repo(tmp_path): ...
def test_union_sums_hits():
    assert union([{"a": {1: 1}}, {"a": {1: 2, 2: 0}}]) == {"a": {1: 3, 2: 0}}

def test_uncovered_blocks_bridge_uninstrumented_lines():
    hits = {10: 0, 11: 0, 13: 0, 14: 3}
    assert uncovered_blocks(hits, {10, 11, 12, 13, 14}) == [(10, 13)]

def test_changed_file_missing_from_lcov_is_reported(): ...
def test_all_mode_reports_functions_below_80_percent(): ...
```

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Implement `lcov.py` and `findings.py`.**
- [ ] **Step 4: Run to verify they pass.** Expected: PASS.
- [ ] **Step 5: Commit** — `feat: LCOV parsing and uncovered-changed-lines findings`

---

### Task 10: Coverage runs, test map, and the Python fixture

**Files:**
- Create: `src/codemate/adapters/__init__.py`, `src/codemate/adapters/typescript.py`, `src/codemate/adapters/python.py`, `src/codemate/coverage/runner.py`, `tests/fixtures/py-pytest/base/**`, `tests/fixtures/py-pytest/head/**`
- Modify: `tests/helpers.py` (add `make_fixture_repo`)
- Test: `tests/test_adapters.py`, `tests/test_coverage_runner.py`

**Interfaces:**
- Consumes: `ProjectRoot`, `TestOverride`, `PhaseContext`, `parse_lcov`, `union`.
- Produces:
  - `class LanguageAdapter(Protocol)` with:
    - `language: str`
    - `is_test_file(path: str) -> bool`
    - `test_files(repo: Path, root: ProjectRoot, ov: TestOverride | None) -> list[str]`
    - `build_command(root: ProjectRoot, ov: TestOverride | None) -> str | None`
    - `coverage_command(repo: Path, root: ProjectRoot, test_file: str, out_dir: Path, ov: TestOverride | None) -> list[str]`
    - `lcov_path(out_dir: Path) -> Path`

    `ADAPTERS: dict[str, LanguageAdapter]` holds `"typescript"` and `"python"`.
  - Default test-file globs (relative to the root, excluding `node_modules/`, `.venv/`, `.codemate/`):
    - vitest: `**/*.{test,spec}.?(c|m)[jt]s?(x)`
    - jest: `**/__tests__/**/*.[jt]s?(x)`, `**/*.{test,spec}.[jt]s?(x)`
    - node: `**/*.test.?(c|m)js`, `**/*-test.?(c|m)js`, `**/*_test.?(c|m)js`, `**/test-*.?(c|m)js`, `**/test/**/*.?(c|m)js`
    - pytest: `**/test_*.py`, `**/*_test.py`

    `ov.files` replaces the defaults.
  - Coverage commands (`ov.command`, when set, replaces the first tokens before the test file):
    - vitest: `["npx", "vitest", "run", <file>, "--coverage.enabled", "--coverage.reporter=lcov", f"--coverage.reportsDirectory={out}"]` → `out/lcov.info`
    - jest: `["npx", "jest", <file>, "--coverage", "--coverageReporters=lcov", f"--coverageDirectory={out}"]` → `out/lcov.info`
    - node: `["node", "--test", "--experimental-test-coverage", "--test-reporter=lcov", f"--test-reporter-destination={out}/lcov.info", <file>]`
    - pytest: `[<python>, "-m", "pytest", <file>, "-q", "-p", "no:cacheprovider", f"--cov={root_dir}", f"--cov-report=lcov:{out}/lcov.info"]`
  - `python_for(repo: Path, root: ProjectRoot, ov: TestOverride | None) -> str` in `adapters/python.py`. First match wins: `ov.python`; `<root>/.venv`; `<repo>/.venv` (`Scripts/python.exe` on Windows, `bin/python` elsewhere); `python`. Task 12 reuses it.
  - `@dataclass CoverageResult(status: PhaseStatus, coverage: CoverageMap, test_map: dict[str, dict[int, list[str]]])`. `test_map[source][line]` is the sorted list of test files that execute that line.
  - `run_coverage(ctx: PhaseContext, root: ProjectRoot) -> CoverageResult`, with status `PhaseStatus(4, root.path, "coverage", …)`:
    1. Run `build_command` once if set. Failure → `failed`, `reason = f"build failed: {first stderr line}"`.
    2. Run every test file's coverage command in a `ThreadPoolExecutor(max_workers=ctx.jobs)`, or 1 worker when `config.mutation.parallel` is false (suites that share state). Each run writes to `raw_dir("coverage", root_slug, str(i))`.
    3. Union the LCOV files and build the test map.
  - Status outcomes:
    - no test files → `skipped`, `"no test files found"`
    - every run 127 → `skipped`, `"test runner not available: <cmd>"`
    - runs exit 0 but no LCOV files written → `skipped`, `"coverage provider not installed"`, plus a hint for the runner: vitest `"@vitest/coverage-v8"`, pytest `"pytest-cov"`
    - every run fails → `failed`, `"tests failed"`
    - some runs fail → `ran`, `"N of M test files failed; coverage is partial"`
  - Cache: `.codemate/cache/testmap-<sha1(root.path + head_sha + sorted (test file, content sha1))[:12]>.json` holds `{coverage, test_map}`. A hit skips all runs and sets `reason = "cached"`.
  - Python fixture (`tests/fixtures/py-pytest`): `pyproject.toml` (`[project] name="billing"`, `[tool.ruff]` with `select = ["F"]`), `billing/__init__.py`, `billing/rules.py`, `billing/report.py`, `tests/test_rules.py`. `head/` changes it to seed, on changed lines:
    - (a) `classify(total, kind, region, channel, tier, coupon)`: 6 params, CCN ≥ 11;
    - (b) a new untested `refund(amount)`;
    - (c) a ~15-line block in `billing/report.py` duplicated into `billing/rules.py`;
    - (d) an unused `import os` (ruff F401).
  - `make_fixture_repo(name: str, tmp_path: Path) -> Path`: copies `base/` into a new repo on `main` and commits, checks out `feature`, overlays `head/` and commits.

- [ ] **Step 1: Write the failing tests**

```python
def test_vitest_coverage_command_shape(tmp_path):
    cmd = ADAPTERS["typescript"].coverage_command(tmp_path, ProjectRoot("", "typescript", "vitest"), "src/a.test.ts", tmp_path / "o", None)
    assert cmd == ["npx", "vitest", "run", "src/a.test.ts", "--coverage.enabled", "--coverage.reporter=lcov",
                   f"--coverage.reportsDirectory={tmp_path / 'o'}"]

def test_jest_node_and_pytest_command_shapes(tmp_path): ...       # one assert per runner, exact lists above
def test_default_test_file_globs_per_runner(tmp_path): ...
def test_python_interpreter_prefers_override_then_root_venv(tmp_path): ...

def test_test_map_from_per_file_lcov(tmp_path):
    # FakeExecutor writes out/lcov.info: test_a hits m.py:1,2; test_b hits m.py:2,3
    res = run_coverage(ctx_with(fake), ProjectRoot("", "python", "pytest"))
    assert res.test_map["m.py"] == {1: ["tests/test_a.py"], 2: ["tests/test_a.py", "tests/test_b.py"], 3: ["tests/test_b.py"]}
    assert res.coverage["m.py"] == {1: 1, 2: 2, 3: 1}

def test_runs_serially_when_parallel_is_false(tmp_path):
    res = run_coverage(ctx_with(fake, parallel=False, jobs=8), root)
    assert fake.max_concurrency == 1

def test_missing_lcov_skips_with_provider_hint(tmp_path): ...   # reason contains "pytest-cov"
def test_partial_failure_is_ran_with_reason(tmp_path): ...      # "1 of 2 test files failed; coverage is partial"
def test_cache_hit_skips_runs(tmp_path): ...                    # second call: fake.calls == [], reason == "cached"

@pytest.mark.slow
def test_python_fixture_real_coverage(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    res = run_coverage(real_ctx(repo, python=sys.executable), ProjectRoot("", "python", "pytest"))
    assert res.status.status == "ran" and "billing/rules.py" in res.coverage
```

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Write the Python fixture** (base + head as specified). `cd` into a `make_fixture_repo` copy and run `python -m pytest -q`. Expected: tests pass.
- [ ] **Step 4: Implement the adapters and `coverage/runner.py`.**
- [ ] **Step 5: Run to verify they pass** — `pytest tests/test_adapters.py tests/test_coverage_runner.py -v` and then with `-m slow`. Expected: PASS.
- [ ] **Step 6: Commit** — `feat: per-test-file coverage runs and the test map`

---

### Task 11: Duplication (jscpd) and the TypeScript fixture

**Files:**
- Create: `src/codemate/phases/duplication.py`, `tests/fixtures/ts-vitest/base/**`, `tests/fixtures/ts-vitest/head/**`, `tests/data/jscpd-report.json`
- Test: `tests/test_duplication.py`

**Interfaces:**
- Consumes: `PhaseContext`, `RootFiles`, `classify`, `finding_id`.
- Produces:
  - `@dataclass(frozen=True) Duplicate(a: Location, b: Location, lines: int, tokens: int)`
  - `parse_jscpd(report: dict, repo: Path, cwd: Path) -> list[Duplicate]` (paths normalized like `parse_lcov`)
  - `run_jscpd(ctx: PhaseContext, rf: RootFiles) -> PhaseOutcome` with `PhaseStatus(3, root, "jscpd", …)`.
- Command, run in the root directory: `["npx", "--yes", "jscpd@4", "--silent", "--reporters", "json", "--output", <raw_dir("jscpd", root_slug)>, "--min-tokens", str(t.duplication_min_tokens), "--ignore", "<comma-joined config.ignore + **/node_modules/**,**/.venv/**,**/dist/**,**/.codemate/**>", "."]`. It reads `<output>/jscpd-report.json`. The whole root is scanned so a changed block duplicated in unchanged code is found.
- Findings:
  - changed mode: keep pairs where either side has changed lines; locate the finding on that side.
  - all mode: every pair, located at `a`.
  - `CM-DUP`, medium. `title = f"Duplicated code ({lines} lines) with {other.file}:{other.start_line}"`, `id = finding_id("CM-DUP", file, start, f"{other.file}:{other.start_line}")`, `details = {"other": {file, start_line, end_line}, "lines", "tokens"}`.
  - npx missing (127) → `skipped`, `"npx not found (Node.js required for jscpd)"`.
- TypeScript fixture (`tests/fixtures/ts-vitest`): `package.json` with devDependencies `vitest`, `@vitest/coverage-v8`, `eslint`, `@eslint/js`, `typescript-eslint`, `typescript`; a committed `package-lock.json`; `eslint.config.mjs` (recommended JS + typescript-eslint recommended); `src/billing.ts`, `src/report.ts`, `test/billing.test.ts`. `head/` seeds the same four issues as the Python fixture: `classify` with 6 params and CCN ≥ 11, an untested `refund`, a duplicated ~15-line block, and an unused variable (`@typescript-eslint/no-unused-vars`).

- [ ] **Step 1: Write the TypeScript fixture** — base + head. In a `make_fixture_repo` copy run `npm install` once to produce the `package-lock.json` (commit it into `base/`), then `npx vitest run`. Expected: tests pass.
- [ ] **Step 2: Record jscpd output** — in that copy run the command above and save `jscpd-report.json` to `tests/data/jscpd-report.json`.
- [ ] **Step 3: Write the failing tests**

```python
def test_parse_recorded_report_finds_seeded_duplicate(tmp_path):
    dups = parse_jscpd(json.loads(DATA.joinpath("jscpd-report.json").read_text()), FIXTURE_COPY, FIXTURE_COPY)
    assert any({d.a.file, d.b.file} == {"src/billing.ts", "src/report.ts"} for d in dups)

def test_changed_mode_keeps_pairs_touching_changed_lines_on_changed_side(): ...
def test_missing_npx_skips_with_reason(): ...       # FakeExecutor → 127; status.reason starts "npx not found"

@pytest.mark.slow
def test_real_jscpd_on_ts_fixture(tmp_path): ...
```

- [ ] **Step 4: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 5: Implement `duplication.py`.**
- [ ] **Step 6: Run to verify they pass** (including `-m slow`). Expected: PASS.
- [ ] **Step 7: Commit** — `feat: duplicated-code findings via jscpd; TypeScript fixture`

---

### Task 12: Lint with the project's own linter

**Files:**
- Create: `src/codemate/phases/lint.py`, `tests/data/eslint.json`, `tests/data/ruff.json`
- Test: `tests/test_lint.py`

**Interfaces:**
- Consumes: `PhaseContext`, `RootFiles`, the Python interpreter discovery from `adapters/python.py`.
- Produces:
  - `has_eslint_config(root_dir: Path) -> bool`: true if any of `eslint.config.{js,mjs,cjs,ts,mts,cts}`, `.eslintrc`, `.eslintrc.{js,cjs,json,yml,yaml}` exists, or `package.json` has `eslintConfig`.
  - `has_ruff_config(root_dir: Path) -> bool`: true if `ruff.toml` or `.ruff.toml` exists, or `pyproject.toml` has `[tool.ruff]`.
  - `parse_eslint(items: list[dict], repo: Path) -> list[LintIssue]` and `parse_ruff(items: list[dict], repo: Path) -> list[LintIssue]`, where `@dataclass(frozen=True) LintIssue(location: Location, rule: str, message: str, severity: Severity, tool: str)`. ESLint severity 2 → medium, 1 → low; ruff → medium.
  - `run_lint(ctx: PhaseContext, rf: RootFiles) -> PhaseOutcome` with `PhaseStatus(4, root, "eslint" | "ruff", …)`.
- Commands, on the root's files only, run in the root directory:
  - `["npx", "--no-install", "eslint", "--format", "json", *files]` — the target's own ESLint, never downloaded.
  - `[<python>, "-m", "ruff", "check", "--output-format", "json", "--exit-zero", *files]`, falling back to `["ruff", …]` if the module is missing.
- No config → `skipped`, `"no ESLint config in <root>"` / `"no ruff config in <root>"`. Tool missing → `skipped`, `"eslint not installed in <root>"`.
- Changed mode keeps issues on changed lines only. `CM-LINT`, `title = f"{tool} {rule}: {message}"`, `id = finding_id("CM-LINT", file, line, f"{rule}:{column}")`.

- [ ] **Step 1: Record outputs** — run both commands on the fixtures (Tasks 10/11) and save them to `tests/data/eslint.json` and `tests/data/ruff.json`.
- [ ] **Step 2: Write the failing tests**

```python
def test_parse_eslint_maps_severity_and_relativizes_windows_paths(tmp_path):
    items = [{"filePath": f"{tmp_path}\\src\\a.ts", "messages": [
        {"ruleId": "no-unused-vars", "severity": 2, "message": "x is unused", "line": 3, "endLine": 3, "column": 7}]}]
    (issue,) = parse_eslint(items, tmp_path)
    assert issue.location.file == "src/a.ts" and issue.severity is Severity.MEDIUM and issue.rule == "no-unused-vars"

def test_parse_recorded_ruff_finds_seeded_unused_import(): ...    # rule "F401", file "billing/rules.py"
def test_no_config_skips_with_reason(tmp_path): ...
def test_changed_mode_keeps_only_changed_lines(): ...
```

- [ ] **Step 3: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 4: Implement `lint.py`.**
- [ ] **Step 5: Run to verify they pass.** Expected: PASS.
- [ ] **Step 6: Commit** — `feat: lint findings from the project's own ESLint or ruff`

---

### Task 13: Report rendering

**Files:**
- Create: `src/codemate/render/__init__.py`, `src/codemate/render/report.py`, `src/codemate/render/templates/report.md.j2`, `src/codemate/render/templates/report.html.j2`, `tests/golden/report.md`
- Test: `tests/test_render.py`

**Interfaces:**
- Consumes: `RunHandle`, `RULES`, `PHASE_TITLES`, `sort_key`.
- Produces:
  - `build_view(handle: RunHandle) -> ReportView`, a plain dataclass tree:
    - header: repo name, mode, base ref and SHAs, dirty, roots, phases;
    - summary: counts per phase × severity, the five worst files by weight high=3 / medium=2 / low=1, and *N of M findings reviewed by AI*;
    - sections: phases 0–5 in order, each split into *On changed lines* and *Elsewhere in changed files* (all mode adds *Unchanged files*);
    - `dismissed`: noise verdicts with their *Why*;
    - `skipped`: phase statuses that are `skipped` or `failed`, with reasons.
  - `render_reports(handle: RunHandle) -> tuple[Path, Path]`: writes `report.md` and `report.html` into the run directory.
  - `evidence_line(f: Finding) -> str`:
    - `CM-CPLX` / `CM-LONG` / `CM-PARAMS`: `"lizard: CCN {ccn}, {nloc} NLOC, {params} params"`
    - `CM-DUP`: `"jscpd: {lines} lines duplicated with {file}:{start}-{end}"`
    - `CM-COV`: `"coverage: lines {a}–{b} never run by any test"` (or `"coverage: no test loads this file"`)
    - `CM-LINT`: `"{tool} {rule}"`
    - agent findings: `"AI finding"`
- Merging rules: tool findings + agent findings; an annotation's `severity_override` replaces the severity, and a `location_override` replaces the location and adds the label *inferred*. A `noise` verdict moves the finding to `dismissed`. Without an annotation, *Why* and *Fix* read **"Not reviewed by AI"**. Agent findings carry the label **AI finding**.
- **Markdown entry** (plan decision: the spec's agreed fields and order, as a Markdown list so it renders):

  ```
  ### CM-CPLX-3f9a1c2e · Cyclomatic complexity · `billing/rules.py:12` · **medium**
  *Phase 0 — Cyclomatic complexity*

  - **What:** Cyclomatic complexity 14 in `classify`
  - **Why:** …
  - **Evidence:** lizard: CCN 14, 31 NLOC, 6 params
  - **Fix:** …
  ```

- **HTML**: the same content. One `<details>` per entry, open for high severity. Inline `<style>` with `prefers-color-scheme` light/dark. No `<script>`, no `<link>`, no external URLs.

- [ ] **Step 1: Write the failing tests** (the run dir is built by hand in a fixture: 4 tool findings, 1 agent finding, a relevant annotation, a noise annotation, a skipped phase)

```python
def test_markdown_matches_golden(run_dir):
    md, _ = render_reports(run_dir)
    assert md.read_text(encoding="utf-8") == GOLDEN.read_text(encoding="utf-8")

def test_html_is_self_contained(run_dir):
    _, html = render_reports(run_dir)
    text = html.read_text(encoding="utf-8")
    assert "<link" not in text and "<script" not in text and "http://" not in text and "https://" not in text

def test_html_contains_every_finding_id(run_dir): ...
def test_noise_goes_to_dismissed_with_reason(run_dir): ...
def test_unannotated_entry_says_not_reviewed_by_ai(run_dir): ...
def test_severity_and_location_overrides_apply_and_mark_inferred(run_dir): ...
def test_skipped_phase_listed_with_reason(run_dir): ...
```

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Implement `report.py` and both templates; write `tests/golden/report.md`** by rendering once and reading it line by line against the entry format above before committing it.
- [ ] **Step 4: Run to verify they pass.** Expected: PASS.
- [ ] **Step 5: Commit** — `feat: Markdown and self-contained HTML report`

---

### Task 14: `codemate review` orchestration

**Files:**
- Create: `src/codemate/review.py`
- Modify: `src/codemate/cli.py` (the `review` handler)
- Test: `tests/test_review.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `@dataclass ReviewOptions(base: str | None = None, all_files: bool = False, phases: set[int] | None = None, jobs: int | None = None)`
  - `review(repo: Path, opts: ReviewOptions, executor: CommandExecutor | None = None) -> RunHandle`
  - CLI: `codemate review [--repo PATH] [--base REF] [--all] [--phases 0,3,4] [--jobs N]` prints the run directory and exits 0. `ScopeError`/`ConfigError` → message on stderr, exit 2.
- Flow:
  1. Load the config and `collect_changes`, then `find_roots(changes.files)`.
  2. Create the run (`state = "running"`). Write `changes.json` (`ChangeSet.to_dict()`) and `roots` into `run.json`. Register a `pending` status for every (phase, root, tool). Tool names per root: `lizard` (phases 0 and 3), `jscpd` (3), `coverage` (4), and `eslint` for typescript roots / `ruff` for python roots (4).
  3. Per root, when phase 4 is enabled: `run_coverage`, then `coverage_findings`. The function metrics come from `analyze_functions` in all mode.
  4. Run `run_lizard`, `run_jscpd` and `run_lint` for every root in a `ThreadPoolExecutor(jobs)`, concurrently with step 3. Each outcome updates its status and appends its findings as soon as it completes.
  5. Record placeholder statuses as `skipped`: phase 1 → `"mutation testing arrives in M2"`; phase 2 → `"needs phase 1"`; phase 5 → `"N+1 arrives in M6"`. Record each orphan file in a skipped reason under phase 0, `"no project manifest for: <files>"`. Phases outside `--phases` / `phases_enabled` → `skipped`, `"disabled"`.
  6. Any exception inside a phase → that status becomes `failed`, `reason = f"{type(e).__name__}: {e}"`. The others continue.
  7. Set `state = "ended"` and call `render_reports`.
- `jobs` default: `opts.jobs` → `config.jobs` → `os.cpu_count()`.

- [ ] **Step 1: Write the failing tests**

```python
def test_failing_phase_does_not_stop_others(tmp_path, monkeypatch):
    repo = make_fixture_repo("py-pytest", tmp_path)
    monkeypatch.setattr("codemate.review.run_lint", boom)            # raises RuntimeError("x")
    h = review(repo, ReviewOptions(), executor=fake_all_ok)
    statuses = {(s.phase, s.tool): s for s in h.read_info().phases}
    assert statuses[(4, "ruff")].status == "failed" and statuses[(4, "ruff")].reason == "RuntimeError: x"
    assert any(f.rule == "CM-CPLX" for f in h.read_findings())

def test_coverage_failure_still_runs_other_phases(tmp_path): ...    # Review Focus 4: tests fail → coverage "failed", CM-CPLX + CM-LINT present, report lists it
def test_placeholder_phases_are_skipped_with_reasons(tmp_path): ...
def test_cli_review_missing_base_exits_2(tmp_path, capsys): ...     # Review Focus 1 through the CLI

@pytest.mark.slow
def test_python_fixture_end_to_end(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    h = review(repo, ReviewOptions(), executor=SubprocessExecutor())   # [tests] python override → sys.executable via codemate.toml written by the test
    rules = {f.rule for f in h.read_findings()}
    assert {"CM-CPLX", "CM-PARAMS", "CM-DUP", "CM-COV", "CM-LINT"} <= rules
    assert (h.dir / "report.md").exists() and (h.dir / "report.html").exists()
    porcelain = git(repo, "status", "--porcelain").splitlines()
    assert all(line.startswith("?? .codemate/") or line == "?? codemate.toml" for line in porcelain)

@pytest.mark.slow
def test_typescript_fixture_end_to_end(tmp_path): ...   # npm ci first; same rule set; skip if npm is missing
```

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Implement `review.py` and the CLI handler.**
- [ ] **Step 4: Run to verify they pass** (unit, then `-m slow`). Expected: PASS. The `git status` assertion confirms Codemate wrote only under `.codemate/`.
- [ ] **Step 5: Commit** — `feat: codemate review orchestrates scope, coverage and tool phases`

---

### Task 15: Agent-facing commands

**Files:**
- Create: `src/codemate/bundle.py`
- Modify: `src/codemate/cli.py` (handlers for `findings`, `show`, `annotate`, `add-finding`, `render`)
- Test: `tests/test_agent_commands.py`

**Interfaces:**
- Consumes: `RunStore`, `ChangeSet.from_dict` (via `changes.json`), `classify`, `render_reports`, `AGENT_RULES`, `RULES`.
- Produces (all take `--repo PATH` and `--run ID`, default `latest`):
  - **`findings [--pending] [--min-severity high|medium|low]`** prints one line per finding: `f"{id}  {severity}  {scope}  {file}:{line}  {title}"`, ordered by `sort_key`, covering tool and agent findings. With `--pending`, it shows only unannotated findings, at most `max_annotations - len(annotations)` of them, and ends with one of:
    - `# {n} pending shown, {m} more beyond the annotation budget`
    - `# {n} pending`
    - `# annotation budget used up ({max})`
  - **`show <id>`** prints `bundle.context_bundle(handle, repo, finding_id) -> str`:
    - a header line (id, rule, severity, scope);
    - the location;
    - the code from 10 lines before to 10 lines after, with line numbers and `>` marking changed lines;
    - for `CM-DUP`, the same excerpt for the other location;
    - `evidence.details` as indented JSON.

    Unknown id → stderr `unknown finding <id>`, exit 2.
  - **`annotate <id> --verdict relevant|noise --why TEXT [--fix TEXT] [--severity S] [--location FILE:LINE]`**: `--fix` is required when relevant. It appends an `Annotation` with `created_at` = UTC ISO time. Unknown id or a missing `--fix` → exit 2.
  - **`add-finding --rule R --file F --line L [--end-line E] --title T --why W --fix X [--severity S]`**: `R` must be in `AGENT_RULES`, and `F` must exist in the repo; otherwise exit 2. It builds a `Finding` with `origin="agent"`, `phase = RULES[R].phase`, `id = finding_id(R, F, L, title)`, scope from `classify` against `changes.json`, `evidence = Evidence("agent", None, {})`, and severity from `--severity` or the rule default (`CM-SMELL-AI` → medium). It also appends a `relevant` annotation carrying the why and fix. Prints the new id.
  - **`render`** calls `render_reports` and prints both paths.

- [ ] **Step 1: Write the failing tests** (a prepared run dir in `tmp_path`, driven through `main([...])`)

```python
def test_pending_respects_budget(run_with_5_findings, capsys):
    write_config(max_annotations=3); annotate_one()
    assert main(["findings", "--repo", repo, "--pending"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 3 and out[-1] == "# 2 pending shown, 2 more beyond the annotation budget"

def test_show_marks_changed_lines_and_includes_evidence(...): ...
def test_annotate_relevant_requires_fix(...): ...           # exit 2
def test_annotate_unknown_id_exits_2(...): ...
def test_add_finding_rejects_tool_rules(...): ...           # --rule CM-CPLX → exit 2
def test_add_finding_classifies_scope_and_self_annotates(...): ...
def test_render_prints_both_paths(...): ...
```

- [ ] **Step 2: Run to verify they fail.** Expected: FAIL.
- [ ] **Step 3: Implement `bundle.py` and the handlers.**
- [ ] **Step 4: Run to verify they pass.** Expected: PASS.
- [ ] **Step 5: Commit** — `feat: findings, show, annotate, add-finding and render commands`

---

### Task 16: The Codemate agent, README, and an end-to-end check

**Files:**
- Create: `D:\Dev\agents-skills\agents\codemate.md` (outside this repo; that folder is not under git), `README.md`

**Interfaces:**
- Consumes: the CLI from Tasks 14–15.

- [ ] **Step 1: Write `README.md`** — what Codemate is (one paragraph), install (`pip install -e .` / `pipx install git+https://github.com/PedroBluhm/codemate`), the commands with their flags, `codemate.toml` keys, where runs are written, and what M1 does not do yet (mutation, N+1).

- [ ] **Step 2: Write the agent definition** with this frontmatter, then a body that covers each point below:

```
---
name: codemate
description: AI-assisted code review with the codemate engine. Reviews the current repo's changed files (or the whole repo when asked), judges every finding, writes Why and Fix, and returns the Markdown and HTML report paths. Use when asked to review a branch, PR or codebase with codemate.
tools: Bash, Read, Grep, Glob
---
```

  - **Never edit files.** Record everything through `codemate` commands.
  - Run `codemate review` (`--all` / `--base` only when the user asked). The run directory is the last line of output.
  - Loop: `codemate findings --pending`. For each id: `codemate show <id>`, read more code only when the bundle isn't enough, then `codemate annotate`. Stop when the output says the budget is used up or nothing is pending.
  - How to judge each rule:
    - `CM-CPLX`: why this function's branching is risky here; a concrete split.
    - `CM-DUP`: whether the copies must change together; where the shared code should live.
    - `CM-COV`: which behaviour is untested; the missing test's inputs and assertion.
    - `CM-LINT`: whether it is a real defect.
    - `CM-LONG` / `CM-PARAMS`: a concrete restructuring.
    - Use `noise` with a reason when a finding doesn't matter.
  - After the pending loop, read the changed code once more:
    - design smells → `add-finding --rule CM-SMELL-AI`;
    - convention breaks, checked against the project's own convention docs (paths from `codemate.toml` or the defaults), quoting the rule → `CM-CONV`;
    - query-in-a-loop patterns → `CM-N1-SUSPECT`, low severity.
  - `codemate render`. Reply with the counts per phase, the number reviewed, and both report paths.

- [ ] **Step 3: End-to-end check, by hand.** In Claude Code, in a fresh copy of the Python fixture (`make_fixture_repo` into a scratch folder, with a `codemate.toml` pointing `[tests]` `python` at an interpreter that has `pytest-cov`), ask: *"Use the codemate agent to review this branch."* Expected:
  - every finding in `report.md` has *Why* and *Fix*, or sits under *Dismissed* with a reason;
  - at least one *AI finding*;
  - `git status --porcelain` shows only `.codemate/` (and `codemate.toml`).

  Record what didn't match as follow-ups for M2.

- [ ] **Step 4: Run the whole suite** — `pytest -v` then `pytest -m slow -v`. Expected: all PASS.

- [ ] **Step 5: Commit** — `git add README.md && git commit -m "docs: README; codemate agent definition lives in agents-skills"`
