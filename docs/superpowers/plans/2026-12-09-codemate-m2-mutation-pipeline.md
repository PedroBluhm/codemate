# Codemate M2 — Mutation Pipeline (TypeScript) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `codemate review` mutation-tests the changed, covered lines of TypeScript roots that test with Vitest or Jest. It runs Stryker in parallel batches built from the test map and appends `CM-MUT` findings as each batch finishes. The agent triages them (Phase 2) while the run continues in the background.

**Architecture:** After a root's coverage run, the language-neutral pipeline (`src/codemate/mutation/`) groups the changed, covered lines into batches by the test files that cover them. Each batch runs through the root's adapter mutator (Stryker for TypeScript) in its own sandbox, under a CPU budget shared by the whole run. Each finished batch's results are turned into findings and appended straight away. `review --detach` prepares the run, starts a background engine process and returns. `status` and `findings --wait` let the agent follow the run while it grows. Python roots and `node:test` roots record mutation as skipped until M4 and M3.

**Tech Stack:** As in M1 (Python ≥ 3.11, `lizard`, `jinja2`, pytest). Also Stryker **10.1.1** (`@stryker-mutator/core` plus `vitest-runner` or `jest-runner`), run with the target's Node; Stryker 10 needs Node ≥ 22. When the target has no Stryker 10, `npm` installs it into `<repo>/.codemate/tools/`.

**Spec:** `docs/superpowers/specs/2026-12-08-codemate-design.md`: §6.2, §6.3 and §9, plus §5's CLI table for `--detach`, `status` and `findings --wait`. **Previous plan:** `docs/superpowers/plans/2026-12-08-codemate-m1-engine-core.md`, which holds the Milestones table and M1's Global Constraints.

## What the spike established (2026-12-09)

Run on a scratch copy of `tests/fixtures/ts-vitest`, with Stryker 10.1.1, Node 24.14 and npm 11.9:

- **Installing Stryker.** In `<repo>/.codemate/tools/stryker-10.1.1-vitest/`, the command `npm install --omit=peer --legacy-peer-deps @stryker-mutator/core@10.1.1 @stryker-mutator/vitest-runner@10.1.1` took 11 s and 53 MB, and installed no vitest.
- **How the runner finds vitest.** The runner does `import 'vitest/node'` from its own install location. That import resolves by walking up the folder's ancestors to `<repo>/node_modules/vitest`. At run time the runner then loads the project's own vitest, found from the working directory.
  - So a root whose vitest is not in `<repo>/node_modules` or above it cannot use this tools folder.
- **Running a batch.** `node <tools>/node_modules/@stryker-mutator/core/bin/stryker.js run <absolute config path under .codemate/>`, run from the root as working directory, exited 0 in 9 s.
  - Stryker honoured the `mutate` line ranges (`src/billing.ts:11-37`) and `testFiles` (`test/billing.test.ts`).
  - The config set `tempDirName` to an absolute path outside the repo and `jsonReporter.fileName` to an absolute path under `.codemate/`. Afterwards, `git status --porcelain --ignored` showed nothing new except `.codemate/`.
- **The JSON report** (`schemaVersion` 1.0):
  - `files` is keyed by root-relative POSIX path; each entry holds `source` and `mutants[]`.
  - Each mutant has `id`, `mutatorName`, `replacement`, `status`, `coveredBy`/`killedBy` (test ids), `static`, and `location.start/end`.
  - Lines and columns in `location` are 1-based, and the end column is exclusive.
  - `testFiles[path].tests[]` maps test ids to names.
  - `projectRoot` and `config` hold absolute paths.
- **No-coverage mutants on covered lines.** Stryker reports `NoCoverage` mutants on lines that LCOV calls covered. Example: a `BlockStatement` mutant at `17:29–19:4` starts on a covered `if (…) {` line whose body never runs.
- **Prior art.** turnwell's `score.mjs` drops `StringLiteral` mutants whose text matches a Tailwind-prefix regex (the default below). Its configs already pass an absolute `tempDirName` outside the repo.

## Global Constraints

M1's Global Constraints still bind: writes only under `<target>/.codemate/` (sandboxes excepted, see below), no language assumptions outside `src/codemate/adapters/` and `scope/roots.py`, exit codes 0/2/1, repo-relative POSIX paths, Windows 10 and Linux, `skipped`/`failed` statuses with a reason, no LLM calls, and the findings ordering. In addition:

- **Stryker version.** Pinned to **`10.1.1`**. Runner packages: `vitest` → `@stryker-mutator/vitest-runner`, `jest` → `@stryker-mutator/jest-runner`.
- **Where Stryker comes from.** The target's own Stryker is used only when its core is version `10.x` and the runner package is installed next to it. Otherwise Codemate's own copy lives in **`<repo>/.codemate/tools/stryker-10.1.1-<runner>/`**. Codemate never writes to the target's manifests, lockfiles or `node_modules`.
- **Sandboxes.** Stryker sandboxes go in the **system temp dir**, at `tempfile.gettempdir()/codemate/<run id>/<root slug>/batch-<n>`, never inside the repo. Each is removed when its batch ends, whatever happened. A sandbox left in the repo would hold copies of the test files, which the target's own `vitest`/`jest` would then pick up.
- **Per-batch files.** `<run>/raw/mutation/<root slug>/batch-<n>.config.json`, `batch-<n>.log` and `batch-<n>.json` (the report).
- **`CM-MUT`.** One finding per (file, start line) that has at least one survived mutant.
  - Severity is **high** when that line is changed and **medium** otherwise. The id is `finding_id("CM-MUT", file, line, "")`.
  - Killed, timed-out and errored mutants are never findings, and neither are no-coverage mutants: spec §6.2 says those are "reported once, as coverage".
- **Class-string filter.** It applies to mutants whose `mutator == "StringLiteral"` and whose original text matches this pattern with `re.match`. The default comes from turnwell's `score.mjs`:

  ```python
  DEFAULT_CLASS_STRING_PATTERN = r"""^['"`]?(h-|bg-|grid|flex|text-|border|w-|inline-|min-|shrink|sr-only|truncate|px-|gap-|mt-|ml-|rounded)"""
  ```
- **`CODEMATE_WORKER`.** Every test process Codemate starts (coverage runs and Stryker batches) gets **`CODEMATE_WORKER=<n>`**. `n` is 1 or more and unique among the processes running at that moment.
- **Waiting and liveness.**
  - `findings --wait` is capped at **540** s and polls every **1** s.
  - The engine writes a heartbeat every **5** s. A run still marked `running` whose heartbeat is more than **30** s old is reported as **`stopped`**.

## Plan decisions (owner to check)

Each decision lists what it costs if it turns out wrong.

1. **Stryker is installed per repo** in `.codemate/tools/`, without its peer dependencies, as proven in the spike. *If wrong:* each repo pays one 53 MB install, and a root whose vitest isn't hoisted to the repo top needs Stryker 10 in its own devDependencies. For such a root, mutation is skipped and the reason says exactly that.
2. **Sandboxes live in the system temp dir.** The spec only placed the generated configs under `.codemate/`, and they still are. *If wrong:* nothing.
3. **Each batch runs exactly its covering test files,** through Stryker's `testFiles` option. Stryker's own per-test coverage then narrows each mutant to the tests that reach it. *If wrong:* nothing.
4. **Uncovered lines are never mutated,** as spec §6.2 step 2 says. Each no-coverage mutant Stryker still reports is handled in one of two ways:
   - If its lines overlap an existing `CM-COV` block, it is only counted in the phase's reason.
   - Otherwise it becomes a `CM-COV` finding of its own: "Line N: k mutants no test reaches". These are branches inside lines that LCOV counts as covered.

   Spec §6.2 asked for these mutants to be attached as evidence to the `CM-COV` finding. That isn't possible: `findings.jsonl` is append-only and `CM-COV` lands first. *If wrong:* `CM-COV` would have to be held back until mutation ends.
5. **Placement in the report.**
   - A `CM-MUT` the agent judged *relevant* is shown under **Phase 2 — Relevant mutants**.
   - An unreviewed one stays under Phase 1.
   - *Noise* goes to Dismissed.

   *If wrong:* a template change.
6. **`CODEMATE_WORKER` is a slot number,** like `JEST_WORKER_ID`, not a batch number. Coverage runs get it too. *If wrong:* a project that keys its isolation on the batch number would need different numbers.
7. **`[mutation] parallel = false` also sets Stryker's per-batch concurrency to 1,** because shared state breaks inside a batch too. *If wrong:* slower runs for projects where only separate batches clash.
8. **Defaults until M5's calibration.**
   - Stryker concurrency is 2 when jobs ≥ 4, else 1.
   - Parallel batch slots are `jobs // concurrency`.
   - A root gets at most 2 × slots batches.

   *If wrong:* speed only.
9. **One CPU budget (`--jobs` slots) is shared by every coverage run and every Stryker batch, across all roots.** This fixes the M1 carry-over where coverage could start jobs² processes. *If wrong:* nothing.
10. **Phase 2's status** is `ran` ("surviving mutants are triaged by the agent") whenever phase 1 ran for some root; otherwise it is skipped with the reason. *If wrong:* cosmetic.
11. **`[tests]` keys can be `"<path>:<language>"`.** This fixes the M1 carry-over where a TypeScript root and a Python root in one directory shared one override. *If wrong:* config syntax.
12. **`findings --wait` requires `--pending`.** After the usual footer it adds one line saying whether the run is still going or has stopped. *If wrong:* agent prompt wording.
13. **Jest is proven with a plain CommonJS fixture.** TypeScript under Jest (via ts-jest or babel) stays unproven. *If wrong:* one more fixture.

**M2 carry-overs folded in:**

| Carry-over | Task |
|---|---|
| Torn trailing `.jsonl` line | Task 2 |
| Windows `os.replace` sharing violations | Task 2 |
| `[tests]` keyed by path only | Task 1 |
| jobs² coverage processes | Task 3 |
| Test files missed by `is_test_file` when `[tests] files` is set | Task 7: the discovered test files are never mutated |
| Newlines in a phase reason | Task 9 |
| `--location FILE:0` | Task 8 |
| Agent rule→phase map | Task 11 |
| Spec risk 4 | Task 11 |

The rest of the carry-overs in project memory stay open.

## Review Focus

1. **A batch's initial test run fails.** For example, tests that pass one file at a time fail together, or instrumentation breaks them. Expected:
   - that batch is `failed` with Stryker's first error line;
   - the other batches and phases continue;
   - phase 1 is `ran` with "k of n batches failed".

   Test in Task 7.
2. **npm is offline while Stryker is being installed.** Expected:
   - phase 1 is `skipped` with "could not install Stryker: <npm's first error line>";
   - no staging folder is left in `.codemate/tools/`;
   - phases 0, 3 and 4 are unaffected.

   Test in Task 6.
3. **The detached engine dies mid-run** (killed, or the machine slept). Expected: `status` prints `stopped`, and `findings --pending --wait 300` returns at once with the stopped footer instead of waiting 300 s. Test in Task 8.
4. **On Windows, the agent reads `run.json` while the engine replaces it.** Expected: the engine's write retries and succeeds, and the reader gets the old or new file, never a crash. Test in Task 2.
5. **Every changed line is uncovered, deleted or in a test file.** Expected: phase 1 is `skipped` with "no covered changed lines to mutate", and no `npm` or Stryker command runs. Test in Task 7.

## File Structure

```
src/codemate/
  __main__.py              python -m codemate (the detached engine's entry point)           Task 8
  config.py                class_string_pattern; "<path>:<language>" test keys; test_override  Task 1
  model.py                 PhaseStatus.batches; Dismissed                                    Task 2
  store.py                 torn lines, Windows retries, dismissed.jsonl, heartbeat           Task 2
  slots.py                 CpuSlots: shared CPU budget and worker numbers                    Task 3
  phases/base.py           PhaseContext.slots; PhaseOutcome.dismissed                        Tasks 3, 7
  coverage/runner.py       one slot + CODEMATE_WORKER per test-file run; CoverageResult.test_files  Task 3
  adapters/mutation.py     LineRange, Batch, Mutant, MutantStatus, Mutator protocol, ...     Tasks 4–6
  adapters/stryker.py      StrykerMutator: provisioning, batch config, run, report parsing   Task 6
  adapters/__init__.py     LanguageAdapter.mutator                                           Task 6
  adapters/typescript.py   mutator = StrykerMutator()                                        Task 6
  adapters/python.py       mutator = UnsupportedMutator("mutmut", ...)                       Task 6
  mutation/__init__.py
  mutation/batches.py      plan_batches, parallelism                                         Task 4
  mutation/findings.py     mutants → CM-MUT / partial CM-COV / Dismissed, MutationTally      Task 5
  mutation/pipeline.py     run_mutation: setup, batches in parallel, one outcome per batch   Task 7
  review.py                coverage → mutation chaining, phase-2 status, prepare/execute     Tasks 7, 8
  engine.py                Heartbeat, run_state, spawn_engine                                Task 8
  exec.py                  CREATE_NO_WINDOW for tool processes on Windows                    Task 8
  cli.py                   review --detach, status, findings --wait, _engine                 Task 8
  bundle.py                mutants block in `show`                                           Task 9
  render/report.py + templates   CM-MUT evidence, Phase 2 placement, engine-dismissed appendix  Task 9
tests/
  data/stryker-report.json        recorded from a real run, scrubbed                         Task 6
  fixtures/js-jest/{base,head}/   CommonJS + Jest fixture                                    Task 10
  test_slots.py test_batches.py test_mutation_findings.py test_stryker.py
  test_pipeline.py test_engine.py test_mutation_e2e.py
README.md                                                                                    Task 11
D:\Dev\agents-skills\agents\codemate.md   (not a git repo)                                   Task 11
```

---

### Task 1: Mutation config and per-language test overrides

**Files:**
- Modify: `src/codemate/config.py`
- Modify: `src/codemate/coverage/runner.py:120`, `src/codemate/phases/lint.py:83` (the two `ctx.config.tests.get(...)` calls)
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `DEFAULT_CLASS_STRING_PATTERN: str`, the constant in Global Constraints.
  - `MutationConfig.class_string_pattern: str = DEFAULT_CLASS_STRING_PATTERN`. `""` turns the filter off. `load_config` compiles it after the file, environment and CLI layers have been applied; an invalid pattern raises `ConfigError("mutation.class_string_pattern: invalid regular expression: <re error>")`. The `CODEMATE_MUTATION_CLASS_STRING_PATTERN` environment variable comes from the existing `_env_fields`.
  - `[tests]` keys are `"<path>"` or `"<path>:<language>"`. The path part is normalized by `_normalize_root`, as today. The language must be in `typing.get_args(codemate.scope.roots.Language)`; anything else raises `ConfigError("tests: unknown language '<lang>' in '<key>'")`.
  - `Config.test_override(self, root_path: str, language: str) -> TestOverride | None` tries `tests[f"{root_path}:{language}"]`, then `tests[root_path]`, then returns `None`.

- [ ] **Step 1: Write the failing tests**

```python
def test_class_string_pattern_default_matches_tailwind_literal(tmp_path):
    pattern = load_config(tmp_path, {}, {}).mutation.class_string_pattern
    assert re.match(pattern, '"h-4 w-4 rounded"')
    assert not re.match(pattern, '"percent must be between 0 and 100"')

def test_class_string_pattern_rejects_invalid_regex(tmp_path):
    (tmp_path / "codemate.toml").write_text('[mutation]\nclass_string_pattern = "(["\n')
    with pytest.raises(ConfigError, match="mutation.class_string_pattern: invalid regular expression"):
        load_config(tmp_path, {}, {})

def test_test_override_prefers_the_language_key(tmp_path):
    (tmp_path / "codemate.toml").write_text(
        '[tests]\n"apps/api" = { command = "a" }\n"apps/api:python" = { command = "b" }\n'
    )
    cfg = load_config(tmp_path, {}, {})
    assert cfg.test_override("apps/api", "python").command == "b"
    assert cfg.test_override("apps/api", "typescript").command == "a"
    assert cfg.test_override("apps/web", "typescript") is None

def test_test_override_language_key_normalizes_the_path(tmp_path):
    (tmp_path / "codemate.toml").write_text('[tests]\n"./apps/api/:python" = { command = "b" }\n".:typescript" = { command = "c" }\n')
    cfg = load_config(tmp_path, {}, {})
    assert cfg.test_override("apps/api", "python").command == "b"
    assert cfg.test_override("", "typescript").command == "c"

def test_test_override_rejects_an_unknown_language(tmp_path):
    (tmp_path / "codemate.toml").write_text('[tests]\n"apps/api:ruby" = { command = "x" }\n')
    with pytest.raises(ConfigError, match="unknown language 'ruby' in 'apps/api:ruby'"):
        load_config(tmp_path, {}, {})
```

- [ ] **Step 2:** Run `pytest tests/test_config.py -v`. Expected: the 5 new tests FAIL.
- [ ] **Step 3:** Implement the config changes, and switch both `ctx.config.tests.get(...)` call sites to `ctx.config.test_override(root.path, root.language)`.
- [ ] **Step 4:** Run `pytest -m "not slow" -q`. Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add src/codemate/config.py src/codemate/coverage/runner.py src/codemate/phases/lint.py tests/test_config.py
git commit -m "feat: [mutation] class_string_pattern and [tests] keys per root language"
```

---

### Task 2: A run store that another process can read while the engine writes

**Files:**
- Modify: `src/codemate/model.py`, `src/codemate/store.py`
- Test: `tests/test_store.py`, `tests/test_model.py`

**Interfaces:**
- Produces (`model.py`):
  - `PhaseStatus.batches: dict[str, int] | None = None`, with keys `total`, `done` and `failed`. Old `run.json` files without the key load as `None`.
  - `@dataclass(frozen=True) class Dismissed` with fields `rule: str`, `file: str`, `line: int`, `reason: str`, `detail: str`, `tool: str`, plus `to_dict()` and `Dismissed.from_dict(d)`.
- Produces (`store.py`):
  - `RunHandle.append_dismissed(items: Iterable[Dismissed]) -> None` and `RunHandle.read_dismissed() -> list[Dismissed]`, both on the file `dismissed.jsonl`.
  - `RunHandle.write_heartbeat(at: float) -> None` writes the file `heartbeat` as `f"{at:.3f}\n"` through `_write_atomic`. `RunHandle.read_heartbeat() -> float | None` returns `None` when the file is missing or can't be parsed.
  - `_read_lines` ignores a last segment that doesn't end in `"\n"`: that line is still being written.
  - `_write_atomic` retries `os.replace` on `PermissionError` up to `REPLACE_RETRIES = 40` times, sleeping `RETRY_SLEEP_S = 0.05` between tries, then re-raises. Every file read in the store goes through one helper that retries `PermissionError` the same way.
  - Single-writer rule, documented in the module docstring: the engine is the only writer of `run.json`, `findings.jsonl`, `dismissed.jsonl` and `heartbeat`; CLI commands write only `annotations.jsonl`.

- [ ] **Step 1: Write the failing tests**

```python
def test_read_findings_ignores_a_torn_last_line(tmp_path):
    run = new_run(tmp_path)                       # the file's existing run fixture/helper
    run.append_findings([FINDING])
    with open(run.dir / "findings.jsonl", "a", encoding="utf-8", newline="\n") as fh:
        fh.write('{"id": "CM-COV-')               # no newline: the engine is mid-write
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

def test_phase_status_batches_round_trip():           # tests/test_model.py
    status = PhaseStatus(1, "", "stryker", "running", batches={"total": 3, "done": 1, "failed": 0})
    info = RunInfo("r", "running", "changed", "main", "b", "h", False, [], [status])
    assert RunInfo.from_dict(info.to_dict()).phases[0].batches == {"total": 3, "done": 1, "failed": 0}
    legacy = info.to_dict(); del legacy["phases"][0]["batches"]
    assert RunInfo.from_dict(legacy).phases[0].batches is None
```

- [ ] **Step 2:** Run `pytest tests/test_store.py tests/test_model.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement as specified in the Interfaces block.
- [ ] **Step 4:** Run `pytest -m "not slow" -q`. Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add src/codemate/model.py src/codemate/store.py tests/test_store.py tests/test_model.py
git commit -m "feat: run store tolerates a reader in another process; dismissed.jsonl and heartbeat"
```

---

### Task 3: One CPU budget and worker numbers for every test process

**Files:**
- Create: `src/codemate/slots.py`
- Modify: `src/codemate/phases/base.py`, `src/codemate/coverage/runner.py`
- Test: `tests/test_slots.py`, `tests/test_coverage_runner.py`

**Interfaces:**
- Produces:
  - `class CpuSlots`:
    - `__init__(self, total: int)`, with total ≥ 1, and a `total` property.
    - `hold(self, n: int = 1) -> ContextManager[int]`. It blocks until `min(n, total)` slots are free and holds them for the `with` block. It yields the lowest worker number ≥ 1 that no other active `hold` has. Use a `threading.Condition`.
  - `PhaseContext.slots: CpuSlots | None = None`, a new last field. `__post_init__` sets `CpuSlots(self.jobs)` when it is `None`, so existing constructors keep working.
  - `CoverageResult.test_files: list[str]`: the repo-relative POSIX paths of every test file discovered for the root. It is filled on `ran` results (cached ones too) and on `failed` results, and is `[]` when none were found.
  - Each per-test-file coverage run holds 1 slot. Its env is `adapter.coverage_env(out_dir)` plus `CODEMATE_WORKER=<worker>`.

- [ ] **Step 1: Write the failing tests**

```python
def test_hold_never_exceeds_total():
    slots, lock, active, peak = CpuSlots(3), threading.Lock(), [0], [0]
    def work(n):
        with slots.hold(n):
            with lock:
                active[0] += min(n, 3); peak[0] = max(peak[0], active[0])
            time.sleep(0.02)
            with lock:
                active[0] -= min(n, 3)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(work, [1, 2, 2, 1, 3, 1, 2, 1, 5]))
    assert peak[0] <= 3

def test_hold_caps_a_request_at_total():
    with CpuSlots(2).hold(5) as worker:        # returns instead of deadlocking
        assert worker == 1

def test_workers_are_unique_among_concurrent_holders():
    slots, seen, barrier = CpuSlots(4), [], threading.Barrier(4)
    def work(_):
        with slots.hold(1) as worker:
            seen.append(worker)
            barrier.wait(timeout=5)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(work, range(4)))
    assert sorted(seen) == [1, 2, 3, 4]

def test_a_released_worker_number_is_reused():
    slots = CpuSlots(2)
    with slots.hold() as first:
        pass
    with slots.hold() as second:
        pass
    assert first == second == 1
```

In `tests/test_coverage_runner.py`, using the file's existing `FakeExecutor` setup:
- `test_coverage_runs_get_codemate_worker`: every recorded env has `CODEMATE_WORKER` with a value in `{"1", …, str(jobs)}`.
- `test_coverage_processes_respect_the_shared_slots`: `ctx.jobs = 4` but `ctx.slots = CpuSlots(1)`, with a sleeping handler. Assert `executor.max_concurrency == 1`.
- `test_coverage_result_lists_repo_relative_test_files`: a root at `apps/web` with `test/a.test.ts`. Assert `result.test_files == ["apps/web/test/a.test.ts"]`.

- [ ] **Step 2:** Run `pytest tests/test_slots.py tests/test_coverage_runner.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement `slots.py`, `PhaseContext.slots`, and the coverage changes.
- [ ] **Step 4:** Run `pytest -m "not slow" -q`. Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add src/codemate/slots.py src/codemate/phases/base.py src/codemate/coverage/runner.py tests/test_slots.py tests/test_coverage_runner.py
git commit -m "feat: one CPU budget for every test process, with CODEMATE_WORKER numbers"
```

---

### Task 4: Batches from the test map

**Files:**
- Create: `src/codemate/adapters/mutation.py` (types shared by Tasks 4–7), `src/codemate/mutation/__init__.py` (empty), `src/codemate/mutation/batches.py`
- Test: `tests/test_batches.py`

**Interfaces:**
- Produces (`adapters/mutation.py`):

```python
@dataclass(frozen=True)
class LineRange:
    file: str        # repo-relative POSIX
    start: int
    end: int         # inclusive

@dataclass(frozen=True)
class Batch:
    number: int                      # 1-based, in order of first range
    ranges: tuple[LineRange, ...]    # sorted by (file, start)
    test_files: tuple[str, ...]      # repo-relative, sorted: union of the covering files of its lines
```

- Produces (`mutation/batches.py`):
  - `plan_batches(lines: Mapping[str, set[int]], test_map: TestMap, max_batches: int) -> list[Batch]`, where `TestMap` comes from `coverage/runner.py`. It works in four steps:
    1. Keep only the lines present in `test_map[file]`, then group them by `tuple(test_map[file][line])`.
    2. Sort the groups by that key.
    3. If there are more groups than `max(1, max_batches)`, split the sorted list into contiguous chunks balanced by line count. This is O(g log g) and never pairwise:

       ```
       target = ceil(total_lines / max_batches); chunks, current, size = [], [], 0
       for group in groups:
           current.append(group); size += len(group.lines)
           if size >= target and len(chunks) < max_batches - 1:
               chunks.append(current); current, size = [], 0
       if current: chunks.append(current)
       ```

       Otherwise each group is its own chunk.
    4. Each chunk becomes one batch: its ranges are the maximal runs of consecutive line numbers per file. Batches are sorted by their first range and numbered from 1.
  - `parallelism(jobs: int, parallel: bool) -> tuple[int, int]` returns `(slots, concurrency)`:
    - `(1, 1)` when `parallel` is false;
    - otherwise `concurrency = 2 if jobs >= 4 else 1` and `slots = max(1, jobs // concurrency)`.

- [ ] **Step 1: Write the failing tests**

```python
A, B = "t/a.test.ts", "t/b.test.ts"
TM = {"src/a.ts": {1: [A], 2: [A], 3: [A], 5: [A, B]}, "src/b.ts": {10: [B], 11: [B]}}

def shape(batches):
    return [(b.number, b.test_files, [(r.file, r.start, r.end) for r in b.ranges]) for b in batches]

def test_uncovered_lines_are_dropped():
    assert shape(plan_batches({"src/a.ts": {1, 4}}, TM, 8)) == [(1, (A,), [("src/a.ts", 1, 1)])]

def test_lines_group_by_their_covering_test_files():
    assert shape(plan_batches({"src/a.ts": {1, 2, 3, 5}, "src/b.ts": {10, 11}}, TM, 8)) == [
        (1, (A,), [("src/a.ts", 1, 3)]),
        (2, (A, B), [("src/a.ts", 5, 5)]),
        (3, (B,), [("src/b.ts", 10, 11)]),
    ]

def test_groups_merge_into_balanced_chunks():
    assert shape(plan_batches({"src/a.ts": {1, 2, 3, 5}, "src/b.ts": {10, 11}}, TM, 2)) == [
        (1, (A,), [("src/a.ts", 1, 3)]),
        (2, (A, B), [("src/a.ts", 5, 5), ("src/b.ts", 10, 11)]),
    ]

def test_nothing_covered_means_no_batches():
    assert plan_batches({"src/a.ts": {4}, "src/c.ts": {1}}, TM, 4) == []

@pytest.mark.parametrize("jobs, parallel, expected", [
    (1, True, (1, 1)), (2, True, (2, 1)), (4, True, (2, 2)), (8, True, (4, 2)), (8, False, (1, 1)),
])
def test_parallelism(jobs, parallel, expected):
    assert parallelism(jobs, parallel) == expected
```

- [ ] **Step 2:** Run `pytest tests/test_batches.py -v`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement the code.
- [ ] **Step 4:** Run `pytest tests/test_batches.py -v`. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add src/codemate/adapters/mutation.py src/codemate/mutation tests/test_batches.py
git commit -m "feat: mutation batches grouped by the test files that cover each line"
```

---

### Task 5: Findings from mutants

**Files:**
- Modify: `src/codemate/adapters/mutation.py`
- Create: `src/codemate/mutation/findings.py`
- Test: `tests/test_mutation_findings.py`

**Interfaces:**
- Produces (`adapters/mutation.py`):

```python
class MutantStatus(StrEnum):
    KILLED = "killed"; SURVIVED = "survived"; NO_COVERAGE = "no_coverage"
    TIMEOUT = "timeout"; ERROR = "error"; IGNORED = "ignored"

@dataclass(frozen=True)
class Mutant:
    id: str
    file: str                 # repo-relative POSIX
    start_line: int
    start_col: int            # 1-based
    end_line: int
    end_col: int              # 1-based, exclusive
    mutator: str              # e.g. "LogicalOperator", "StringLiteral"
    original: str             # source text the mutant replaces
    replacement: str
    status: MutantStatus
    covered_by: tuple[str, ...]   # test names
    killed_by: tuple[str, ...]
    static: bool = False

    def to_evidence(self) -> dict: ...
    # keys: id, mutator, line, column, end_line, original, replacement, status, covered_by (list), static
```

- Produces (`mutation/findings.py`):
  - `@dataclass class MutationTally` with int fields `killed`, `survived`, `timeout`, `no_coverage`, `errors` and `dismissed`, all defaulting to 0.
    - `add(other) -> None`.
    - `summary() -> str`, exactly `f"{killed} killed, {survived} survived, {timeout} timed out, {no_coverage} no coverage, {errors} errors"`, plus `f"; {dismissed} dismissed as class strings"` when `dismissed > 0`.
  - `@dataclass class MutationFindings` with `findings: list[Finding]`, `dismissed: list[Dismissed]` and `tally: MutationTally`.
  - `mutation_findings(mutants, changes, language, raw_ref, coverage_gaps, class_pattern, tool) -> MutationFindings`. The parameter types are `Sequence[Mutant]`, `ChangeSet`, `str`, `str | None`, `Sequence[Location]`, `str` and `str`; `coverage_gaps` are the `CM-COV` locations.

  It applies these rules, in this order:
  1. **Class strings.** If `class_pattern` is non-empty, `mutator == "StringLiteral"` and `re.match(class_pattern, original)` matches, then: `dismissed += 1`, and if the status is `SURVIVED` or `NO_COVERAGE`, append `Dismissed("CM-MUT", file, start_line, "class-string mutant", f"`{o}` → `{r}`", tool)`. The mutant is then excluded from everything below.
  2. **Counted only.** `KILLED`, `TIMEOUT` and `ERROR` increment `killed`, `timeout` and `errors`. `IGNORED` is skipped.
  3. **Survived.** `SURVIVED` increments `survived`, and the mutant is grouped by `(file, start_line)` into one `CM-MUT` finding per group.
  4. **No coverage.** `NO_COVERAGE` increments `no_coverage`. If `start_line..end_line` overlaps a gap in the same file, nothing more happens. Otherwise the mutant is grouped by `(file, start_line)` into a partial-coverage `CM-COV` finding.

  `o` and `r` are the original and replacement text with whitespace runs collapsed to one space, each cut to 60 characters followed by `…` when longer. In a group, "first mutant" means first by `(start_col, id)`; evidence lists the mutants in that order.

  The **`CM-MUT` finding** for a group:

  | Field | Value |
  |---|---|
  | id | `finding_id("CM-MUT", file, line, "")` |
  | phase | 1 |
  | severity | `HIGH` if `classify(...)` is `CHANGED_LINES`, else `MEDIUM` |
  | location | `Location(file, line, line)` |
  | evidence | `Evidence(tool, raw_ref, {"mutants": [...]})` |
  | title (k = 1) | ``f"Surviving mutant: `{o}` → `{r}`"`` |
  | title (k > 1) | ``f"{k} surviving mutants: `{o}` → `{r}` and {k-1} more"`` (from the first mutant) |
  | message (k = 1) | ``f"No test failed when `{o}` became `{r}` on line {line}"`` |
  | message (k > 1) | `f"No test failed for any of the {k} mutants on line {line}"` |

  The **partial-coverage `CM-COV` finding** for a group:

  | Field | Value |
  |---|---|
  | id | `finding_id("CM-COV", file, line, "mutants")` |
  | phase | 4 |
  | severity | `MEDIUM` |
  | location | `Location(file, line, max end_line)` |
  | evidence | `Evidence(tool, raw_ref, {"lines": [line, end], "mutants": [...], "partial": True})` |
  | title (k = 1) | `f"Line {line}: a mutant no test reaches"` |
  | title (k > 1) | `f"Line {line}: {k} mutants no test reaches"` |
  | message | `f"Tests run line {line} but never reach the code these mutants change"` |

  Findings are returned sorted by `(file, line, rule)`.

- [ ] **Step 1: Write the failing tests**

```python
S, K, NC, T = MutantStatus.SURVIVED, MutantStatus.KILLED, MutantStatus.NO_COVERAGE, MutantStatus.TIMEOUT
CHANGES = ChangeSet("changed", "main", "b", "h", False, ["src/a.ts"], {"src/a.ts": {10, 11, 12}})

def m(id, line, status, mutator="EqualityOperator", original="total > 0", replacement="total >= 0",
      col=5, end_line=None, covered=("billing > totals",)):
    return Mutant(id, "src/a.ts", line, col, end_line or line, col + 9, mutator, original, replacement,
                  status, covered, ())

def run(mutants, gaps=(), pattern=""):
    return mutation_findings(mutants, CHANGES, "typescript", "raw/mutation/root-typescript/batch-1.json",
                             list(gaps), pattern, "stryker")

def test_survivors_on_one_line_make_one_high_finding():
    out = run([m("1", 10, S), m("2", 10, S, original="a", replacement="b", col=20), m("3", 10, K)])
    [f] = out.findings
    assert (f.id, f.phase, f.severity, f.scope) == (finding_id("CM-MUT", "src/a.ts", 10, ""), 1, Severity.HIGH, Scope.CHANGED_LINES)
    assert f.title == "2 surviving mutants: `total > 0` → `total >= 0` and 1 more"
    assert [d["id"] for d in f.evidence.details["mutants"]] == ["1", "2"]
    assert (out.tally.survived, out.tally.killed) == (2, 1)

def test_a_survivor_off_the_changed_lines_is_medium():
    [f] = run([m("1", 40, S)]).findings
    assert (f.severity, f.scope) == (Severity.MEDIUM, Scope.CHANGED_FILE)
    assert f.message == "No test failed when `total > 0` became `total >= 0` on line 40"

def test_killed_timed_out_and_errors_are_only_counted():
    out = run([m("1", 10, K), m("2", 11, T), m("3", 12, MutantStatus.ERROR)])
    assert out.findings == [] and (out.tally.killed, out.tally.timeout, out.tally.errors) == (1, 1, 1)

def test_no_coverage_inside_a_coverage_gap_is_only_counted():
    out = run([m("1", 11, NC)], gaps=[Location("src/a.ts", 11, 12)])
    assert out.findings == [] and out.tally.no_coverage == 1

def test_no_coverage_on_a_covered_line_becomes_partial_coverage():
    out = run([m("1", 10, NC, mutator="BlockStatement", original="{ return 1; }", replacement="{}", end_line=12)],
              gaps=[Location("src/a.ts", 20, 21)])
    [f] = out.findings
    assert (f.rule, f.phase, f.id) == ("CM-COV", 4, finding_id("CM-COV", "src/a.ts", 10, "mutants"))
    assert f.title == "Line 10: a mutant no test reaches"
    assert f.evidence.details["lines"] == [10, 12] and f.evidence.details["partial"] is True

def test_class_string_mutants_are_dismissed_not_reported():
    out = run([m("1", 10, S, mutator="StringLiteral", original='"h-4 w-4"', replacement='""')],
              pattern=DEFAULT_CLASS_STRING_PATTERN)
    assert out.findings == [] and out.tally.dismissed == 1
    assert out.dismissed == [Dismissed("CM-MUT", "src/a.ts", 10, "class-string mutant", '`"h-4 w-4"` → `""`', "stryker")]

def test_an_empty_pattern_turns_the_filter_off():
    out = run([m("1", 10, S, mutator="StringLiteral", original='"h-4"', replacement='""')], pattern="")
    assert [f.rule for f in out.findings] == ["CM-MUT"]

def test_mutant_text_is_collapsed_and_cut():
    [f] = run([m("1", 10, S, original="a\n      b", replacement="x" * 70)]).findings
    assert f.title == "Surviving mutant: `a b` → `" + "x" * 60 + "…`"

def test_tally_summary():
    assert MutationTally(3, 2, 0, 1, 0, 1).summary() == \
        "3 killed, 2 survived, 0 timed out, 1 no coverage, 0 errors; 1 dismissed as class strings"
```

- [ ] **Step 2:** Run `pytest tests/test_mutation_findings.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the code.
- [ ] **Step 4:** Run `pytest tests/test_mutation_findings.py -v`. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add src/codemate/adapters/mutation.py src/codemate/mutation/findings.py tests/test_mutation_findings.py
git commit -m "feat: CM-MUT per line, partial-coverage CM-COV and engine-dismissed class strings"
```

---

### Task 6: The Stryker adapter

**Files:**
- Modify: `src/codemate/adapters/mutation.py`, `src/codemate/adapters/__init__.py`, `src/codemate/adapters/typescript.py`, `src/codemate/adapters/python.py`
- Create: `src/codemate/adapters/stryker.py`, `tests/data/stryker-report.json`
- Modify: `tests/helpers.py`, adding `npm_ci_or_skip(repo)` (moved from `tests/test_review.py:148-151`; skips the test when npm is missing or `npm ci` fails), `new_run_in(repo) -> RunHandle` (a fresh run with an empty phase list) and `git(repo, *args) -> str`. Tasks 7–10 reuse them.
- Test: `tests/test_stryker.py`

**Interfaces:**
- Consumes: `Batch`, `LineRange`, `Mutant`, `MutantStatus` (Tasks 4–5); `repo_relative(path, repo, cwd)` from `coverage/lcov.py`; `PhaseContext` (with `run.raw_dir`); `ProjectRoot.slug`.
- Produces (`adapters/mutation.py`):

```python
class MutatorUnavailable(Exception):
    """str(error) is the skip reason shown in the report."""

@dataclass(frozen=True)
class MutatorTool:
    command: tuple[str, ...]          # argv prefix, e.g. ("node", "<abs>/@stryker-mutator/core/bin/stryker.js")
    version: str
    source: Literal["target", "codemate"]

@dataclass
class BatchResult:
    mutants: list[Mutant]
    raw_ref: str | None               # run-relative POSIX path of the raw report
    error: str | None = None          # one line, when the batch failed

class Mutator(Protocol):
    tool: str
    def skip_reason(self, root: ProjectRoot) -> str | None: ...
    def setup(self, repo: Path, root: ProjectRoot, executor: CommandExecutor) -> MutatorTool: ...  # raises MutatorUnavailable
    def run_batch(self, ctx: PhaseContext, root: ProjectRoot, tool: MutatorTool, batch: Batch,
                  concurrency: int, worker: int) -> BatchResult: ...

class UnsupportedMutator:             # tool, reason; skip_reason() -> reason; setup/run_batch raise MutatorUnavailable(reason)
    def __init__(self, tool: str, reason: str) -> None: ...
```

- `LanguageAdapter` gains `mutator: Mutator`. `TypeScriptAdapter.mutator = StrykerMutator()`. `PythonAdapter.mutator = UnsupportedMutator("mutmut", "Python mutation testing arrives in M4")`.
- Produces (`adapters/stryker.py`):
  - **Constants:** `STRYKER_VERSION = "10.1.1"`, `RUNNER_PACKAGES = {"vitest": "@stryker-mutator/vitest-runner", "jest": "@stryker-mutator/jest-runner"}`, `INSTALL_TIMEOUT_S = 600`, `BATCH_TIMEOUT_S = 1800`.
  - **`class StrykerMutator`** with `tool = "stryker"`.
  - **`skip_reason(root)`** returns `"node:test mutation testing arrives in M3"` for runner `node`, else `None`.
  - **`setup(repo, root, executor)`** tries three things in order:
    1. *The target's own Stryker.* Check the root directory and each parent up to and including the repo. In the first one where `node_modules/@stryker-mutator/core/package.json` has a version starting with `"10."` and `node_modules/<runner package>/package.json` exists, return `MutatorTool(("node", str(<that core>/bin/stryker.js)), version, "target")`.
    2. *Codemate's copy.* Let `final = repo/.codemate/tools/f"stryker-{STRYKER_VERSION}-{runner}"`. If `final/node_modules/@stryker-mutator/core/package.json` exists, use it. Otherwise install it, under a process-wide `threading.Lock` per `final` path, re-checking `final` once the lock is held:
       - Create a staging folder `final.with_name(f"{final.name}.tmp-{os.getpid()}-{threading.get_ident()}")` and write `{"private": true}` to its `package.json`.
       - Run `["npm", "install", "--no-audit", "--no-fund", "--omit=peer", "--legacy-peer-deps", f"@stryker-mutator/core@{STRYKER_VERSION}", f"{pkg}@{STRYKER_VERSION}"]` with the staging folder as cwd and `INSTALL_TIMEOUT_S` as the timeout.
       - Exit code 127: delete the staging folder and raise `MutatorUnavailable("npm not available")`.
       - Any other non-zero exit code: delete the staging folder and raise `MutatorUnavailable(f"could not install Stryker: {line}")`. `line` is the first stderr line starting with `npm error`, else the first non-blank stderr or stdout line.
       - Exit code 0: `os.replace(staging, final)`. If `final` appeared in the meantime, delete the staging folder and use `final`.
    3. *The vitest check,* only for the `vitest` runner with source `codemate`. Some directory among the repo and its parents must contain `node_modules/vitest/package.json`. Otherwise raise `MutatorUnavailable("vitest is not in <repo>/node_modules, where Codemate's Stryker loads it from; add @stryker-mutator/core and @stryker-mutator/vitest-runner 10 to this root's devDependencies")`.
  - **`batch_config(root_dir: Path, batch: Batch, runner: str, concurrency: int, sandbox: Path, report: Path) -> dict`** is pure. It returns exactly this dict:

    | Key | Value |
    |---|---|
    | `testRunner` | `runner` |
    | `plugins` | `[RUNNER_PACKAGES[runner]]` |
    | `coverageAnalysis` | `"perTest"` |
    | `concurrency` | `concurrency` |
    | `mutate` | `[f"{rel}:{start}-{end}" …]`, root-relative POSIX |
    | `testFiles` | root-relative POSIX test files |
    | `tempDirName` | `sandbox.as_posix()` |
    | `cleanTempDir` | `"always"` |
    | `ignorePatterns` | `["/.codemate", "/.git"]` |
    | `reporters` | `["json"]` |
    | `jsonReporter` | `{"fileName": report.as_posix()}` |
    | `allowEmpty` | `True` |
    | `incremental` | `False` |
    | `logLevel` | `"info"` |
    | `fileLogLevel` | `"off"` |
  - **`run_batch(ctx, root, tool, batch, concurrency, worker)`** does the following:
    - The sandbox is `Path(tempfile.gettempdir()) / "codemate" / ctx.run.dir.name / root.slug / f"batch-{batch.number}"`.
    - Write `batch-<n>.config.json` under `ctx.run.raw_dir("mutation", root.slug)`.
    - Run `[*tool.command, "run", str(config)]` with the root directory as cwd, env `{"CODEMATE_WORKER": str(worker), "FORCE_COLOR": "0"}` and `BATCH_TIMEOUT_S` as the timeout.
    - Write stdout followed by stderr to `batch-<n>.log`. Always run `shutil.rmtree(sandbox, ignore_errors=True)` afterwards.
    - Results:
      - exit code 124 → `BatchResult([], None, "timed out after 30 minutes")`;
      - a non-zero exit code, or no report file → `error = stryker_error(stdout + "\n" + stderr) or f"exit code {rc}"`;
      - otherwise → `BatchResult(parse_report(json, ctx.repo, root_dir), "raw/mutation/<slug>/batch-<n>.json")`.
  - **`stryker_error(text: str) -> str | None`** removes ANSI codes (`\x1b\[[0-9;]*m`), then returns the message from the first line matching `\bERROR\s+\S+\s+(.*)`. If no line matches, it returns the last non-blank line, or `None` for empty text.
  - **`parse_report(data: dict, repo: Path, root_dir: Path) -> list[Mutant]`**:
    - File keys go through `repo_relative(key, repo, root_dir)`; files outside the repo are dropped.
    - `original` is the text of `source` from (start line, start column) to (end line, end column), with the end exclusive.
    - Status map: `Killed`→KILLED, `Survived`→SURVIVED, `NoCoverage`→NO_COVERAGE, `Timeout`→TIMEOUT, `CompileError` and `RuntimeError`→ERROR, `Ignored` and `Pending`→IGNORED.
    - `coveredBy` and `killedBy` ids are mapped to names through `testFiles[*].tests[*]`; an unknown id stays as is.
    - Mutants are returned sorted by `(file, start_line, start_col, id)`.

- [ ] **Step 1: Write the slow test that runs real Stryker**

```python
@pytest.mark.slow
def test_stryker_runs_one_batch_on_the_fixture(tmp_path):
    repo = make_fixture_repo("ts-vitest", tmp_path)
    npm_ci_or_skip(repo)                                  # same pattern as tests/test_review.py:148-151
    ctx = PhaseContext(repo, new_run_in(repo), load_config(repo, {}, {}),
                       collect_changes(repo, "main", False), SubprocessExecutor(), 2)
    root, mutator = ProjectRoot("", "typescript", "vitest"), StrykerMutator()
    tool = mutator.setup(repo, root, ctx.executor)
    batch = Batch(1, (LineRange("src/billing.ts", 11, 16),), ("test/billing.test.ts",))
    result = mutator.run_batch(ctx, root, tool, batch, 2, 1)
    assert result.error is None, (ctx.run.dir / "raw/mutation/root-typescript/batch-1.log").read_text()
    survivor = next(m for m in result.mutants if m.status is MutantStatus.SURVIVED and m.start_line == 14)
    assert survivor.original == 'kind === "wholesale" && total > 1000'
    ignored = git(repo, "status", "--porcelain", "--ignored").splitlines()
    assert set(ignored) == {"!! .codemate/", "!! node_modules/"}
    assert not (Path(tempfile.gettempdir()) / "codemate" / ctx.run.dir.name / "root-typescript" / "batch-1").exists()
```

- [ ] **Step 2:** Run `pytest tests/test_stryker.py -m slow -v`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement `adapters/stryker.py`, the protocol types, and the adapter attributes. Then run Step 2 again. Expected: PASS. Stryker needs Node ≥ 22: when `node --version` is older, the test skips with that reason.
- [ ] **Step 4: Record the test data.** Run Stryker once more with the same batch config, but `mutate` = `["src/billing.ts:11-20"]`, and save the report as `tests/data/stryker-report.json`. Then:
  - delete the `config` key;
  - set `projectRoot` to `"<root>"`;
  - check it contains at least one `Survived`, one `Killed`, and one multi-line `NoCoverage` mutant.
- [ ] **Step 5: Write the fast tests**

```python
def test_parse_report_maps_status_text_and_tests(tmp_path):
    data = json.loads((DATA / "stryker-report.json").read_text(encoding="utf-8"))
    mutants = parse_report(data, tmp_path, tmp_path)
    assert {m.file for m in mutants} == {"src/billing.ts"}
    s = next(m for m in mutants if m.status is MutantStatus.SURVIVED and m.mutator == "LogicalOperator")
    assert (s.start_line, s.original, s.replacement) == (14, 'kind === "wholesale" && total > 1000', 'kind === "wholesale" || total > 1000')
    assert s.covered_by == ("billing > classifies retail and wholesale",)
    assert any(m.status is MutantStatus.NO_COVERAGE and m.end_line > m.start_line for m in mutants)
    assert any(m.status is MutantStatus.KILLED for m in mutants)

def test_parse_report_prefixes_the_root_path(tmp_path):
    data = json.loads((DATA / "stryker-report.json").read_text(encoding="utf-8"))
    assert {m.file for m in parse_report(data, tmp_path, tmp_path / "apps" / "web")} == {"apps/web/src/billing.ts"}
```

Further fast tests, using `FakeExecutor` and a `tmp_path` repo:
- `test_batch_config_is_exact`: a root at `apps/web` with the batch `(LineRange("apps/web/src/a.ts", 3, 5),)` / `("apps/web/test/a.test.ts",)`. The result equals the full dict from the table above, including `mutate == ["src/a.ts:3-5"]` and `testFiles == ["test/a.test.ts"]`.
- `test_setup_prefers_the_targets_stryker_10`: fake `node_modules/@stryker-mutator/core/package.json` with version `10.0.2`, plus the runner package. Expect `source == "target"` and no npm call.
- `test_setup_ignores_a_targets_stryker_9`: the same fake at version `9.6.1`. Expect it to install.
- `test_setup_installs_into_codemate_tools`: the npm handler writes `node_modules/@stryker-mutator/core/package.json` in its cwd. Assert the exact npm argv, that `.codemate/tools/stryker-10.1.1-vitest` exists, that no `.tmp-` sibling remains, and that `source == "codemate"`.
- `test_setup_reuses_an_installed_tool`: a second `setup` makes no npm call.
- `test_failed_install_leaves_nothing_behind` (Review Focus 2): npm exits 1 with stderr `"npm error code ENOTFOUND\nnpm error network request failed"`. Expect `MutatorUnavailable("could not install Stryker: npm error code ENOTFOUND")` and an empty `.codemate/tools/`.
- `test_setup_without_npm`: with no rule, the call returns 127. Expect `"npm not available"`.
- `test_setup_needs_vitest_reachable_from_the_repo_top`: expect `MutatorUnavailable` whose message starts `"vitest is not in"`.
- `test_node_runner_is_skipped_until_m3` and `test_python_mutator_is_skipped_until_m4`.
- `test_stryker_error`: `"\x1b[31m12:00:01 (4242) ERROR DryRunExecutor One or more tests failed in the initial test run\x1b[39m"` gives `"One or more tests failed in the initial test run"`.
- `test_run_batch_failure_reports_the_error_and_removes_the_sandbox`: the fake writes nothing and exits 1 with that ERROR line. Expect `result.error` to be that message, the log file to exist, and the sandbox to be gone.
- `test_run_batch_timeout`: exit code 124 gives `error == "timed out after 30 minutes"`.
- `test_run_batch_sets_the_worker`: the recorded env has `CODEMATE_WORKER == "3"` and `FORCE_COLOR == "0"`.

- [ ] **Step 6:** Run `pytest tests/test_stryker.py -v` (fast) and `pytest tests/test_stryker.py -m slow -v`. Expected: all pass.
- [ ] **Step 7: Commit**

```bash
git add src/codemate/adapters tests/test_stryker.py tests/data/stryker-report.json
git commit -m "feat: Stryker 10 mutator: provisioning under .codemate/tools, batch config, report parsing"
```

---

### Task 7: The mutation pipeline inside `codemate review`

**Files:**
- Create: `src/codemate/mutation/pipeline.py`
- Modify: `src/codemate/phases/base.py`, `src/codemate/review.py`
- Test: `tests/test_pipeline.py`, `tests/test_review.py`

**Interfaces:**
- Consumes: `CoverageResult` (`.status`, `.test_map`, `.test_files`; Task 3), `plan_batches` and `parallelism` (Task 4), `mutation_findings` (Task 5), `ADAPTERS[lang].mutator` and `MutatorUnavailable` (Task 6), `ctx.slots` (Task 3), `PhaseStatus.batches` and `RunHandle.append_dismissed` (Task 2).
- Produces:
  - `PhaseOutcome.dismissed: list[Dismissed] = field(default_factory=list)`.
  - `run_mutation(ctx: PhaseContext, rf: RootFiles, coverage: CoverageResult, coverage_gaps: Sequence[Location]) -> Iterator[PhaseOutcome]`. Its statuses use the key `(1, root.path, root.language, mutator.tool)`. The steps, in order:
    1. If `mutator.skip_reason(root)` returns a reason, yield `skipped` with it.
    2. If coverage's status isn't `ran`, yield `skipped` with `f"needs coverage ({status}: {reason})"`, or `f"needs coverage ({status})"` when there is no reason.
    3. Choose the lines to mutate. The source files are the files in `rf.files` that aren't `adapter.is_test_file(f)` and aren't in `coverage.test_files`.
       - In changed mode, take `changes.changed_lines.get(f, set())`.
       - In all mode, take `set(coverage.test_map.get(f, {}))`.
    4. `slots, conc = parallelism(ctx.jobs, ctx.config.mutation.parallel)`; `batches = plan_batches(lines, coverage.test_map, 2 * slots)`. If there are no batches, yield `skipped` with `"no covered changed lines to mutate"` (changed mode) or `"no covered lines to mutate"` (all mode). This happens before setup, so no npm call is made.
    5. Call `mutator.setup(...)`. On `MutatorUnavailable`, yield `skipped` with `str(e)`.
    6. Yield `running` with `batches={"total": n, "done": 0, "failed": 0}` and `tool_version`.
    7. Run the batches on `ThreadPoolExecutor(max_workers=min(n, slots))`. Each one runs as `with ctx.slots.hold(conc) as worker: mutator.run_batch(ctx, root, tool, batch, conc, worker)`; an exception turns into `BatchResult([], None, f"{type(e).__name__}: {e}")`.
    8. In `as_completed` order, for each batch:
       - an error increments `failed`;
       - otherwise call `mutation_findings(result.mutants, ctx.changes, root.language, result.raw_ref, coverage_gaps, ctx.config.mutation.class_string_pattern, mutator.tool)` and add its tally;
       - increment `done`, then yield `running` with the updated `batches`, that batch's findings and its `dismissed`.
    9. Finish:
       - **every batch failed:** `failed` with `f"all {n} batches failed; batch {k}: {error}"`, where `k` is the lowest-numbered failed batch;
       - **otherwise:** `ran` with `tally.summary()`, plus `f"; {failed} of {n} batches failed; batch {k}: {error}"` when any failed;
       - in both cases include `duration_s` and `tool_version`.
  - `review.py` changes:
    - **Coverage then mutation.** `_coverage_task` becomes a generator, `_coverage_and_mutation(ctx, rf)`. It yields the coverage outcome as today. Then, if phase 1 is enabled, it continues with `yield from run_mutation(ctx, rf, result, [f.location for f in findings if f.rule == "CM-COV"])`. Its keys are `[key(4, "coverage"), key(1, adapter.mutator.tool)]`.
    - **`_Recorder.record`** drops findings whose `phase` isn't enabled, and appends `outcome.dismissed` through `run.append_dismissed`.
    - **`_Recorder.guarded`** counts a key as recorded only once its status is `ran`, `skipped` or `failed`.
    - **Placeholders.** `_PLACEHOLDERS` keeps only phase 5. With no roots, phase 1 joins `(0, 3, 4)` as "no files to review".
    - **Phase 2.** Its status key is `(2, None, None, "agent")`, registered as:
      - `skipped "disabled"` when phase 2 isn't enabled;
      - `skipped "needs phase 1"` when phase 1 isn't enabled;
      - `pending` otherwise.

      Before `_end`'s sweep, a pending phase 2 becomes `ran "surviving mutants are triaged by the agent"` if any phase-1 status is `ran`, and `skipped "phase 1 did not run"` otherwise.

- [ ] **Step 1: Write the failing tests.** In `tests/test_pipeline.py`, use a `FakeMutator` implementing the protocol. It takes canned `BatchResult`s or errors per batch number, an optional sleep, and records `(batch, concurrency, worker)` together with the set of workers active at that moment.
  - `test_skip_reason_wins`.
  - `test_needs_coverage`: coverage is `failed` / "tests failed". Expect `("skipped", "needs coverage (failed: tests failed)")`.
  - `test_no_covered_changed_lines_skips_before_setup` (Review Focus 5): all changed lines are uncovered. Expect the reason `"no covered changed lines to mutate"` and `fake.setup_calls == 0`.
  - `test_test_files_are_never_mutated`: a changed test file that appears in `coverage.test_files` and in the test map is in no batch range.
  - `test_setup_failure_skips_with_its_reason`.
  - `test_one_outcome_per_batch`: with three batches and `jobs=8`, the outcome sequence is `running(0/3)`, three `running` outcomes with done 1, 2, 3, then `ran`. Each batch's findings arrive in that batch's outcome.
  - `test_a_failed_batch_does_not_stop_the_others` (Review Focus 1): batch 2 fails with `"One or more tests failed in the initial test run"`. The final status is `ran`; its reason ends with `"; 1 of 3 batches failed; batch 2: One or more tests failed in the initial test run"`; `batches == {"total": 3, "done": 3, "failed": 1}`.
  - `test_all_batches_failed`: expect `("failed", "all 2 batches failed; batch 1: boom")`.
  - `test_a_batch_exception_counts_as_failed`: `run_batch` raises `RuntimeError("x")`. Expect the reason to contain `"batch 1: RuntimeError: x"`.
  - `test_parallel_false_runs_one_batch_at_a_time`: every recorded concurrency is 1, and at most one batch is ever active.
  - `test_concurrent_batches_have_distinct_workers`.

  In `tests/test_review.py`, patch `ADAPTERS["typescript"].mutator` with the fake through `monkeypatch.setattr`, and drive coverage with `FakeExecutor` as the existing tests do:
  - `test_review_records_cm_mut_and_settles_phase_2`: expect phase 1 `ran`, phase 2 `("ran", "surviving mutants are triaged by the agent")`, and one `CM-MUT` in `findings.jsonl`.
  - `test_phase_1_disabled_means_phase_2_needs_it`: run with `--phases 0,2,3,4`. Expect phase 2 `skipped "needs phase 1"` and no mutator call.
  - `test_python_root_mutation_waits_for_m4`.
  - `test_partial_coverage_finding_dropped_when_phase_4_disabled`.

  Update existing assertions on the old placeholders.
- [ ] **Step 2:** Run `pytest tests/test_pipeline.py tests/test_review.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement `pipeline.py` and the `review.py` changes.
- [ ] **Step 4:** Run `pytest -m "not slow" -q`. Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add src/codemate/mutation/pipeline.py src/codemate/phases/base.py src/codemate/review.py tests/test_pipeline.py tests/test_review.py
git commit -m "feat: phase 1 runs Stryker batches in parallel after coverage and streams each batch's findings"
```

---

### Task 8: Background runs: `review --detach`, `status`, `findings --wait`

**Files:**
- Create: `src/codemate/engine.py`, `src/codemate/__main__.py`
- Modify: `src/codemate/review.py`, `src/codemate/cli.py`, `src/codemate/exec.py`
- Test: `tests/test_engine.py`, `tests/test_agent_commands.py`, `tests/test_exec.py`

**Interfaces:**
- Produces (`review.py`):
  - `@dataclass class PreparedRun` with fields `repo: Path`, `opts: ReviewOptions`, `config: Config`, `changes: ChangeSet`, `found: RootsResult`, `run: RunHandle` and `jobs: int`.
  - `prepare_review(repo, opts) -> PreparedRun`: everything up to and including `_register`. It also writes `options.json` (`{"base", "all_files", "phases": sorted list or null, "jobs"}`) and a first heartbeat. It raises `ScopeError` and `ConfigError` as `review` does today.
  - `execute_review(prepared, executor=None) -> RunHandle`: runs the tasks inside `Heartbeat(run)`, then `_end`, then renders. The run always ends.
  - `load_prepared(repo, run_id) -> PreparedRun`: rebuilds from `options.json` and `changes.json`, `load_config` with the stored CLI options, and `find_roots` over `changes.files`.
  - `review(repo, opts, executor=None)` becomes `execute_review(prepare_review(repo, opts), executor)`.
- Produces (`engine.py`):
  - `HEARTBEAT_S = 5.0`, `STALE_S = 30.0`.
  - `class Heartbeat(run)` is a context manager. It writes `time.time()` on enter, then every `HEARTBEAT_S` from a daemon thread, and stops on exit.
  - `run_state(run, now: float) -> Literal["running", "ended", "stopped"]`:
    - `ended` when `run.json`'s state is `ended`;
    - `running` when the heartbeat is no more than `STALE_S` before `now`;
    - `stopped` otherwise, including when there is no heartbeat.
  - `spawn_engine(repo, run) -> None`:
    - argv `[sys.executable, "-m", "codemate", "_engine", "--repo", str(repo), "--run", run.dir.name]`, cwd the repo, stdin `DEVNULL`, stdout and stderr appended to `<run>/engine.log`, `close_fds=True`;
    - on Windows, `creationflags = CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB`, retried without `CREATE_BREAKAWAY_FROM_JOB` on `OSError` (a job that forbids breakaway);
    - on POSIX, `start_new_session=True`.
- Produces (`exec.py`): on Windows, every tool process gets `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`, through a small `_popen_kwargs()` helper. The detached engine has no console, so without the flag each `node` or `npx` it starts would open a console window.
- Produces (`__main__.py`): `raise SystemExit(main())`.
- Produces (`cli.py`):
  - **`review --detach`:** prepare, spawn, print the run directory, exit 0.
  - **`_engine --repo R --run ID`:** `load_prepared` then `execute_review`. It is hidden from usage by giving the subparsers an explicit `metavar` that lists only the public commands. An unknown run exits 2.
  - **`status [--repo] [--run]`.** The first line is `run <id>  <state>`, with the state from `run_state`. Then one line per phase status in `run.json` order, with fields separated by two spaces:
    - `<phase>  <root label>  <tool>  <status>`;
    - then, when `batches` is set, `  batches <done>/<total>`, with `, <failed> failed` added when `failed` > 0;
    - then `  <reason>` when there is one.

    The root label is the report's (`apps/api (typescript)`, `. (python)`), or `-` when the status has no root.
  - **`findings --wait SECONDS`:**
    - It needs `--pending`; without it, exit 2 with `--wait needs --pending`. SECONDS is clamped to [0, 540] by `_wait_seconds`.
    - It loops, each time computing exactly what `--pending` prints today. It stops when:
      - there are pending findings,
      - the budget is used up,
      - `run_state` isn't `running`, or
      - the deadline has passed.

      Otherwise it sleeps `WAIT_POLL_S = 1.0`.
    - With `--pending`, one more line follows the existing footer: `# run still going` while the run is running, or `# run stopped before it ended; see codemate status` when it has stopped. Nothing is added once the run has ended.
  - **`annotate --location FILE:N`** with N < 1 exits 2 with `invalid --location '<text>': line must be 1 or greater`.

- [ ] **Step 1: Write the failing tests.** In `tests/test_engine.py` and `tests/test_agent_commands.py`:
  - `test_run_state`: heartbeat at 100.0. Expect `run_state(run, 120.0) == "running"` and `run_state(run, 131.0) == "stopped"`. Once `run.json`'s state is `ended`, expect `"ended"` at any time.
  - `test_heartbeat_ticks_and_stops`: monkeypatch `HEARTBEAT_S` to 0.05. The heartbeat advances while inside the context, and stays the same 0.2 s after exit.
  - `test_prepare_then_load_prepared_round_trips`: options `base "main"`, phases `{0, 3}`, jobs 2. `load_prepared` gives equal `opts` and the same roots.
  - `test_status_lines`: a run with a phase-1 status `running`, `batches {"total": 4, "done": 1, "failed": 1}`, reason `None` prints `1  . (typescript)  stryker  running  batches 1/4, 1 failed`.
  - `test_findings_wait_returns_when_a_finding_arrives`: the run is running with a fresh heartbeat. A thread appends a finding and a heartbeat after 0.5 s. `main([... "findings", "--pending", "--wait", "10"])` returns within 5 s, prints the id, and ends with `"# 1 pending"` then `"# run still going"`.
  - `test_findings_wait_returns_at_once_when_ended`.
  - `test_findings_wait_returns_at_once_when_stopped` (Review Focus 3): the heartbeat is 100 s old. The call returns in under 1 s and its last line is `"# run stopped before it ended; see codemate status"`.
  - `test_findings_wait_needs_pending`: exit 2.
  - `test_wait_seconds_is_capped`: `_wait_seconds(900) == 540` and `_wait_seconds(-1) == 0`.
  - `test_annotate_rejects_line_zero`.
  - `test_tool_processes_get_no_window_on_windows`: skipped off Windows. Asserts the `CREATE_NO_WINDOW` bit is set in `_popen_kwargs()["creationflags"]`.

```python
@pytest.mark.slow
def test_a_detached_review_finishes_after_the_command_returns(tmp_path):
    repo = make_fixture_repo("py-pytest", tmp_path)
    done = subprocess.run([sys.executable, "-m", "codemate", "review", "--detach", "--phases", "0", "--repo", str(repo)],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    run_dir = Path(done.stdout.strip().splitlines()[-1])
    deadline = time.monotonic() + 120
    while json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["state"] != "ended":
        assert time.monotonic() < deadline, (run_dir / "engine.log").read_text(encoding="utf-8")
        time.sleep(0.5)
    assert (run_dir / "report.md").is_file()
```

- [ ] **Step 2:** Run `pytest tests/test_engine.py tests/test_agent_commands.py tests/test_exec.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement the code.
- [ ] **Step 4:** Run `pytest -q`, which includes the slow tests. Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add src/codemate tests/test_engine.py tests/test_agent_commands.py tests/test_exec.py
git commit -m "feat: review --detach runs the engine in the background; status and findings --wait follow it"
```

---

### Task 9: Mutants in the report and in `show`

**Files:**
- Modify: `src/codemate/render/report.py`, `src/codemate/render/templates/report.md.j2`, `src/codemate/render/templates/report.html.j2`, `src/codemate/bundle.py`
- Test: `tests/test_render.py`, `tests/test_agent_commands.py`; update `tests/golden/report.md` only if its synthetic run's output changes

**Interfaces:**
- Produces (`render/report.py`):
  - **`evidence_line`** gets new cases. In these, `n` is the number of distinct `covered_by` names, and the singular form ("test") is used when `n == 1`:
    - `CM-MUT` with one mutant: `f"{tool} mutant #{id} — {n} covering tests, 0 killed it"`.
    - `CM-MUT` with several mutants: `f"{tool} mutants #{a}, #{b}, … — {n} covering tests, 0 killed them"`.
    - `CM-COV` whose details hold `"mutants"`: `f"{tool}: {k} mutants no test reaches (lines {a}–{b})"`, with "mutant" when `k == 1`. This check comes before the existing `"lines"` check.
  - **Phase 2 placement.** In `_entry`, a `CM-MUT` with a `relevant` annotation gets `phase=2` and `phase_title=PHASE_TITLES[2]`. Section counts and summary rows follow that placement.
  - **Engine-dismissed items.** `@dataclass(frozen=True) class DismissedGroup` has fields `rule: str`, `label: str`, `count: int` and `items: list[str]`. Each item reads ``f"`{file}:{line}` — {detail} ({reason})"``, and items are sorted by `(file, line)`. `ReportView.engine_dismissed: list[DismissedGroup]` holds one group per rule, sorted by rule, built from `run.read_dismissed()`. When there is at least one, the summary sentence adds ` Dismissed by the engine: <n>.`, and a `### Dismissed by the engine` subsection goes under the Dismissed section in both Markdown and HTML (HTML-escaped).
  - **`_phase_row`** collapses whitespace in reasons (`" ".join(reason.split())`).
- Produces (`bundle.py`): for `CM-MUT`, and for `CM-COV` whose details hold `"mutants"`, `show` prints a block between the code excerpt and `evidence:`:

```
mutants:
  #8 LogicalOperator at 14:7, covered by 1 test
      - kind === "wholesale" && total > 1000
      + kind === "wholesale" || total > 1000
      tests: billing > classifies retail and wholesale
```

  Each line of a multi-line original or replacement gets its own `- ` or `+ ` prefix. The `tests:` line lists at most 5 names, joined by `"; "`, followed by ` (+<n> more)` when there are more. It is left out when there are none.

- [ ] **Step 1: Write the failing tests**
  - `test_evidence_line_one_mutant`: expect `"stryker mutant #8 — 1 covering test, 0 killed it"`.
  - `test_evidence_line_several_mutants`: expect `"stryker mutants #8, #9 — 2 covering tests, 0 killed them"`.
  - `test_evidence_line_partial_coverage`: expect `"stryker: 2 mutants no test reaches (lines 17–19)"`.
  - `test_a_relevant_mutant_renders_under_phase_2`: `build_view` gives a phase-2 section count of 1, a phase-1 count of 0, and the entry's `phase_title == "Relevant mutants"`.
  - `test_an_unreviewed_mutant_stays_under_phase_1`.
  - `test_engine_dismissed_listed_by_rule`: two `Dismissed` records give one `DismissedGroup("CM-MUT", "Surviving mutant", 2, [...])`. Assert that `report.md` contains `"### Dismissed by the engine"` and `"Dismissed by the engine: 2."`.
  - `test_reason_newlines_do_not_break_the_phases_table`: a reason `"a\nb"` renders the row as `| a b |`.
  - `test_html_is_still_self_contained_with_mutants`: no `<link`, no `src="http`, no `href="http`.
  - `test_show_prints_mutant_diffs`: `context_bundle` contains the four lines from the block above.
- [ ] **Step 2:** Run `pytest tests/test_render.py tests/test_agent_commands.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement the changes.
- [ ] **Step 4:** Run `pytest -m "not slow" -q`. Expected: all pass, with the golden file unchanged unless its input changed.
- [ ] **Step 5: Commit**

```bash
git add src/codemate/render src/codemate/bundle.py tests/test_render.py tests/test_agent_commands.py tests/golden
git commit -m "feat: report places relevant mutants under phase 2 and lists engine-dismissed mutants; show prints mutant diffs"
```

---

### Task 10: A Jest fixture and end-to-end mutation runs

**Files:**
- Create: `tests/fixtures/js-jest/base/package.json`, `base/package-lock.json`, `base/.gitignore` (`node_modules/`), `base/src/price.js`, `base/test/price.test.js`, `head/src/price.js`, `head/test/price.test.js`
- Test: `tests/test_mutation_e2e.py`

`base/package.json`: `{"name": "price", "version": "0.1.0", "private": true, "scripts": {"test": "jest"}, "devDependencies": {"jest": "30.5.2"}}`. Generate `package-lock.json` by running `npm install` inside `tests/fixtures/js-jest/base`; `node_modules` there stays ignored.

`base/src/price.js`:

```js
function price(total, member) {
  if (member) {
    return total * 0.9;
  }
  return total;
}

module.exports = { price };
```

`head/src/price.js`. Line 5's `total > 1000` → `total >= 1000` survives, and line 3 is never run:

```js
function price(total, member) {
  if (total < 0) {
    throw new Error("total must not be negative");
  }
  if (total > 1000 && member) {
    return total * 0.8;
  }
  if (member) {
    return total * 0.9;
  }
  return total;
}

module.exports = { price };
```

`base/test/price.test.js`:

```js
const { price } = require("../src/price");

test("members pay less", () => {
  expect(price(100, true)).toBe(90);
  expect(price(100, false)).toBe(100);
});
```

`head/test/price.test.js`: the base file plus

```js

test("big member orders pay less again", () => {
  expect(price(2000, true)).toBe(1600);
});
```

- [ ] **Step 1: Write the slow tests**

```python
CASES = [("ts-vitest", "src/billing.ts", 14), ("js-jest", "src/price.js", 5)]

@pytest.mark.slow
@pytest.mark.parametrize("fixture, file, line", CASES)
def test_review_reports_the_seeded_surviving_mutant(fixture, file, line, tmp_path):
    repo = make_fixture_repo(fixture, tmp_path)
    npm_ci_or_skip(repo)
    run = review(repo, ReviewOptions(phases={1, 2, 4}, jobs=4))
    phases = {(p.phase, p.tool): p for p in run.read_info().phases}
    mutation = phases[(1, "stryker")]
    assert mutation.status == "ran", mutation.reason
    assert mutation.batches["done"] == mutation.batches["total"] >= 1
    assert phases[(2, "agent")].status == "ran"
    assert any(f.rule == "CM-MUT" and f.location.file == file and f.location.start_line == line
               and f.severity == "high" for f in run.read_findings())
    report = (run.dir / "report.md").read_text(encoding="utf-8")
    assert "Surviving mutant" in report
    ignored = git(repo, "status", "--porcelain", "--ignored").splitlines()
    assert set(ignored) <= {"!! .codemate/", "!! node_modules/"}
    leftovers = Path(tempfile.gettempdir()) / "codemate" / run.dir.name
    assert not leftovers.exists() or not any(leftovers.rglob("*.js"))

@pytest.mark.slow
def test_jest_fixture_coverage_reports_the_uncovered_throw(tmp_path):
    repo = make_fixture_repo("js-jest", tmp_path)
    npm_ci_or_skip(repo)
    run = review(repo, ReviewOptions(phases={4}))
    assert any(f.rule == "CM-COV" and f.location.start_line == 3 for f in run.read_findings())
```

- [ ] **Step 2:** Run `pytest tests/test_mutation_e2e.py -m slow -v`. Expected: the jest cases FAIL (fixture missing) and the vitest case passes.
- [ ] **Step 3:** Create the fixture. If Stryker's jest runner ignores `testFiles` or needs other settings, fix that in `adapters/stryker.py` and add a fast test there for the setting.
- [ ] **Step 4:** Run `pytest -q`. Expected: all pass, slow tests included.
- [ ] **Step 5: Commit**

```bash
git add tests/fixtures/js-jest tests/test_mutation_e2e.py src/codemate/adapters/stryker.py tests/test_stryker.py
git commit -m "test: end-to-end mutation runs on the Vitest and Jest fixtures"
```

---

### Task 11: The agent's Phase 2, the README, and the checks only a real session can make

**Files:**
- Modify: `D:\Dev\agents-skills\agents\codemate.md` (outside the repo, not under git)
- Modify: `README.md`

**Agent changes** (keep the M1 structure and ground rules):
1. **Step 1** runs `codemate review --detach`, plus `--all` or `--base REF` when asked. The last line of output is the run directory. Phase statuses come from `codemate status`, which replaces reading `run.json`; `run.json` is still the place for `base_ref`, `base_sha` and `mode`.
2. **Step 2, while the run is going:** loop `codemate findings --pending --wait 300 --min-severity medium`, handling each finding as in M1.
   - Repeat while the output ends with `# run still going`.
   - On `# run stopped before it ended`, run `codemate status`, say so in the reply, and carry on with what exists.
   - Stop the loop on the budget footer.
3. **Once the run has ended:** run the M1 `codemate findings --pending` loop (all severities) until nothing is left.
4. **Judging `CM-MUT`.**
   - **relevant**, when no test checks the behaviour the mutant changes. *Why* names that behaviour, using the mutant's diff and its covering tests from `show`. *Fix* is the missing test: its inputs and the assertion that fails with the mutant applied.
   - **noise**, when the mutant is equivalent (same behaviour), changes only log or message text, or sits in unreachable or defensive code. Say which, and why for this code.
   - A `CM-COV` that carries mutants is judged as `CM-COV`.
5. **`show`'s description** gains the `mutants:` block.
6. **The reply's counts:**
   - phase 1 = `CM-MUT` not judged relevant;
   - phase 2 = `CM-MUT` judged relevant;
   - the rest are as in M1.

   The rule→phase map gains `CM-MUT`, and the reply gains the engine-dismissed count from the report's summary.

**README changes:**
- The commands table gains `status`, `review --detach` and `findings --wait`.
- A *Mutation testing* section covering:
  - Stryker 10.1.1 and Node ≥ 22;
  - the target's own Stryker 10, or else `.codemate/tools/`;
  - sandboxes in the temp dir;
  - batches built from the test map;
  - `[mutation] parallel`, `class_string_pattern` and `CODEMATE_WORKER`;
  - the limitations: `node:test` in M3, Python in M4, and roots whose vitest isn't at the repo top.
- The `[tests]` example shows a `"<path>:<language>"` key.

- [ ] **Step 1:** Edit the agent file and the README.
- [ ] **Step 2: Agent end-to-end check** (the controller does this, as in M1 Task 16):
  - Build a scratch copy of `ts-vitest` with `make_fixture_repo` and run `npm ci` in it.
  - Dispatch a subagent whose prompt is the agent file's body, working in that repo with `codemate` on PATH.
  - Check that it started with `--detach` and used the `--wait` loop, and that every `CM-MUT` is annotated.
  - Check that `report.md` has a Phase 2 entry with *Why* and *Fix*, and that `git status --porcelain --ignored` lists only `.codemate/` and `node_modules/`.
- [ ] **Step 3: Windows check under Claude Code's own Bash tool.** In a scratch copy, run `codemate review --detach` in one Bash call. Run `codemate status` in a separate call 30 s later, and again after the run ends. The run must be `running` or `ended`, never `stopped`, and must reach `ended` with a report. If it shows `stopped`, read `engine.log` and fix `spawn_engine` before going on.
- [ ] **Step 4: Measure spec risk 4.** On the vitest fixture, record phase 4's `duration_s` from `run.json` next to the wall time of one `npx vitest run --coverage --coverage.reporter=lcov`. If the owner named a real Vitest or Jest repo, repeat the measurement there. Put the numbers in the task report.
- [ ] **Step 5: Commit** (the README only; the agent file isn't under git)

```bash
git add README.md
git commit -m "docs: README covers mutation testing, --detach, status and findings --wait"
```
