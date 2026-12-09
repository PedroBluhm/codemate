# Codemate — design

**Date:** 2026-12-08 · **Status:** draft for owner review · **Repo:** `D:\Dev\codemate` (github.com/PedroBluhm/codemate, empty)

---

## 1. Intent

Codemate is an AI-assisted code review tool. It runs a fixed set of analysis phases over a codebase
and produces a **report with one entry per issue found, in Markdown and HTML**.

| # | Phase (owner's numbering) |
|---|---|
| 0 | Cyclomatic complexity |
| 1 | Mutation testing (batched, parallel, pipelined to go fast) |
| 2 | Triage of the relevant mutants |
| 3 | Bad smells |
| 4 | Code coverage and good practices |
| 5 | N+1 queries |

Tools find the issues. AI decides which ones matter, explains **why**, and proposes a **fix**.

The first version **reports only**. Fixing comes later and is not part of this design.

It must be **as language-agnostic as possible**: v1 supports TypeScript and Python, and adding a
language must mean adding adapters, not changing the core.

### Prior art (the owner's own)

- **telemetry-checker** (`D:\Dev\telemetry-checker`) — the N+1 detector Phase 5 uses (§6.6).
- **turnwell's `tools/quality`** (`E:\dev\workspace\chelabs\turnwell\tools\quality`) — a hand-built
  version of Codemate's TypeScript side, run per ticket:
  - per-ticket Stryker configs mutating only the branch's changed line ranges;
  - `complexity.mjs` (McCabe per function, limited to changed ranges);
  - `score.mjs` (mutation score without pre-existing lines and without Tailwind class-string mutants);
  - `browser-mutant.mjs` (passes Stryker's active mutant into Playwright pages);
  - `stryker-build.mjs` (works around Stryker 9 building before it links `node_modules`).

  The tools live outside the repo "so its package.json and lockfile stay unchanged". Its logs show
  the slow shape: the `command` runner restarting `node --test` for every mutant, coverage analysis
  off, 68 and 80 minutes per run.
- **A batched Stryker run on another machine** went from nearly an hour to under 3 minutes, calling
  `node --test` **once** rather than once per mutant. Phase 1 is designed around that (§6.2).

---

## 2. Goals, non-goals, anti-goals

### Goals

- Review the **changed files by default** — everything changed since the merge-base with `main`,
  plus uncommitted work. `--all` reviews the whole codebase.
- Support **TypeScript and Python from day one**, both behind the same adapter interfaces.
- Produce **one findings file** per run and render **both** `report.md` and `report.html` from it,
  so the two never disagree.
- Keep mutation testing to **minutes** on a typical PR, not the hour turnwell's runs took (§6.2).
- Work **with or without AI**: without the agent, a tools-only report; with the agent, every
  finding gets a verdict, a *Why* and a *Fix*.
- Run on **Windows** (owner's machine) and **Linux**.

### Non-goals (v1)

- Applying fixes.
- Gating: Codemate exits 0 whenever it completes, whatever it found. Non-zero only on its own errors.
- Posting to PRs, SARIF output, GitHub annotations.
- A CI workflow, sharding a run across machines, or merging runs. Codemate runs locally.
- Languages other than TypeScript and Python.
- The engine calling any LLM. All AI work is done by the agent (§4).
- Building telemetry-checker's container/proxy mode — that belongs to the telemetry-checker repo (§6.6).

### Anti-goals (failure even if it technically works)

- **AI silently hiding findings.** Anything the agent judges as noise stays in the report, in a
  "Dismissed" appendix, with the agent's reason.
- **Modifying the target repo.** Codemate writes only under `<target>/.codemate/`. No edits to
  source, config, `package.json`, `pyproject.toml` or lockfiles — generated tool configs live under
  `.codemate/` too.
- **Language assumptions in the core.** "The test runner is pytest" or "files end in `.ts`" belong
  in adapters only.
- **A report nobody reads.** In changed-files mode, issues on changed lines come first and are
  visibly separated from issues elsewhere in the file.

---

## 3. Constraints

- **Stryker covers JS/TS, C# and Scala only.** Python needs a different mutation tool (§6.2).
- **mutmut 3 needs `fork`**, which Windows doesn't have. The owner develops on Windows, so Python
  mutation testing runs in a Linux container there (§6.2). Docker is already in the plan for
  telemetry-checker.
- **Stryker has no runner for `node:test`** that keeps the test process alive. Its `command`
  runner restarts the test command for every mutant, which is why turnwell's runs took over an hour.
- **telemetry-checker is Python-only today** (in-process, DB-API layer). The owner's plan is a
  containerized, language-agnostic mode built in Python; until it exists, TypeScript gets no
  measured N+1 results.
- **A Claude Code subagent cannot start other subagents**, so the agent judges findings one at a
  time. The engine has to filter hard before the agent sees anything.
- **Stryker requires a green initial test run.** A project whose tests fail gets no mutation phase.
- Engine: **Python ≥ 3.11**.

---

## 4. Approaches considered

| | Approach | Trade-offs |
|---|---|---|
| A | Python CLI that calls the Claude API itself | Deterministic, testable, same locally and in CI; needs an API key and per-token billing; we own prompts and context assembly. |
| B | A Claude Code plugin/agent that drives everything | Fastest to start, uses the Claude subscription; but the batched mutation pipeline is process orchestration an AI loop does slowly and unreliably, runs aren't reproducible, raw tool output burns tokens. |
| **C** | **Python engine repo + an agent in the owner's AI suite as the interface and AI layer** | No API key; engine stays deterministic and testable; two pieces to maintain; the AI step needs Claude Code present. |

**Picked: C** (owner's choice). The owner wants Codemate to live in their AI suite of agents, as
the interface. The engine does everything deterministic; the agent is the only place AI happens.

---

## 5. Architecture

```
D:\Dev\agents-skills\agents\codemate.md        ← interface + AI (Claude Code subagent)
        │
        │ 1. codemate review --detach [--all] [--base main]
        ▼
  codemate engine (Python, background) ── runs tools ──► <target>/.codemate/runs/<run-id>/
                                                ├─ run.json           (scope, roots, phase status)
                                                ├─ findings.jsonl     (append-only; grows as phases and batches finish)
                                                ├─ raw/               (each tool's raw output)
                                                └─ report.md / .html  (tools-only render, when the run ends)
        │ 2. while the run is going, and after it ends:
        │    codemate findings --pending --wait
        │    codemate show <id>
        │    codemate annotate <id> ...  ───────► annotations.jsonl (agent's verdicts, Why, Fix)
        │    codemate add-finding ...    ───────► (agent-originated findings go here too)
        │
        │ 3. codemate render
        ▼
  report.md + report.html  (findings merged with annotations)
```

The agent also works alongside the engine: it triages findings from fast phases and finished
mutation batches while later batches are still running. (The mutation pipeline itself is §6.2.)

### CLI surface

| Command | Does |
|---|---|
| `codemate review [--repo PATH] [--base REF] [--all] [--phases 0,1,3] [--jobs N] [--detach]` | Discovers scope and runs all tool phases, appending to `findings.jsonl` as each phase or batch finishes; renders a tools-only report at the end. Foreground by default; `--detach` starts the run in the background and prints the run directory immediately. |
| `codemate status [--run ID]` | Phases done / running / skipped, mutation batches finished, whether the run has ended. |
| `codemate calibrate [--repo PATH] [--sample N]` | Finds the fastest mutation settings for this repo with a Taguchi L9 trial (§6.2.1) and saves them for `review`. |
| `codemate findings [--run ID] [--pending] [--wait SECONDS] [--min-severity S]` | Lists findings; `--pending` = not yet annotated. `--wait` blocks until new pending findings appear or the run ends — capped below Claude Code's 10-minute command limit. Ordered for the agent (§9). |
| `codemate show <finding-id>` | Prints a **context bundle** for one finding: code around the location, the diff hunk, and rule-specific evidence (the mutant's diff and its covering tests, duplicate locations, uncovered lines, SQL fingerprint and count). Keeps the agent's reading consistent and cheap. |
| `codemate annotate <finding-id> --verdict relevant\|noise --why TEXT --fix TEXT [--severity S] [--location FILE:LINE]` | Validates and appends to `annotations.jsonl`. |
| `codemate add-finding --phase N --rule RULE --file F --line L --title T --why W --fix X [--severity S]` | Agent-originated findings (design smells, convention breaks, suspected N+1). Marked `origin: agent`. |
| `codemate render [--run ID]` | Merges findings and annotations; writes `report.md` and `report.html`. Re-runnable any time. |

`--repo` defaults to the current directory. `latest` is an alias for the newest run.

---

## 6. Phases

The report keeps the owner's numbering. **Execution order differs**: coverage runs first, because
Phase 1 batches mutants by the tests that cover them (the test map, §6.0) and Phase 4 reports
from it.

### Execution order

1. **Discover** — changed files and hunks (`git diff` against the merge-base with `--base`, default
   `main`, plus uncommitted and untracked files); project roots (nearest `package.json` or
   `pyproject.toml`/`setup.cfg` per changed file, so monorepos work); language and test runner
   per root.
2. **Coverage** per root → LCOV.
3. **Phase 4 diff coverage** from step 2's LCOV (cheap, so its findings land early).
4. **In parallel:** Phase 0, Phase 1 (batches), Phase 3 tools, Phase 4 linting, Phase 5. Each
   phase — and each mutation batch — appends its findings to `findings.jsonl` the moment it finishes.
5. **Agent, overlapping 3–4:** Phase 2 triage and *Why/Fix* on findings as they arrive (§9).
6. **Run ends:** tools-only report rendered; the agent finishes the remaining findings and the
   agent-only checks (design smells, conventions, N+1 suspicion and call-site location), then
   renders the final report.

A phase that can't run (missing tool, failing tests, not configured) is recorded as **skipped with
a reason**, shown in the report. One phase failing never stops the others.

### 6.0 Coverage (prerequisite)

| | TypeScript | Python |
|---|---|---|
| Runner detection | `vitest` or `jest` from `package.json`; otherwise `node --test` | `pytest` |
| Command | vitest: `--coverage --coverage.reporter=lcov`; jest: `--coverage --coverageReporters=lcov`; node: `--experimental-test-coverage --test-reporter=lcov` | `pytest --cov --cov-report=lcov:<path>` |

Each test file runs **on its own, in parallel**, under coverage. The union is the project's
coverage (Phase 4). The per-file results are the **test map**: which test files execute which
source lines. Phase 1 batches by it. Cached under `.codemate/cache/`, keyed by HEAD and the test
files' hashes.

Projects that compile before testing (`tsc` to `dist/`, as turnwell does) need coverage mapped
back to source through source maps.

Other runners: `codemate.toml` gives the test command. Without one, coverage is skipped, which also
skips Phase 1 and diff coverage for that root.

### 6.1 Phase 0 — Cyclomatic complexity

- **Tool:** `lizard` (both languages; Python dependency of the engine).
- **Finding `CM-CPLX`:** a function with CCN > 10 (medium) or > 20 (high). In changed-files mode,
  only functions that overlap a changed line.
- **Agent:** explains why that function's branching is risky and proposes a concrete split.

### 6.2 Phase 1 — Mutation testing

| | TypeScript | Python |
|---|---|---|
| Tool | **Stryker**, with a runner that keeps the test process alive and switches mutants inside it: `vitest-runner` / `jest-runner`, or **Codemate's own Stryker runner plugin for `node:test`** (none exists upstream). The `command` runner is the last resort, labelled *slow mode* in the report. | **mutmut 3**: loads the code and tests once, then forks a child per mutant that runs only the tests reaching the mutated function. On Windows it runs in a Linux container (WSL also works); natively on Linux. |
| Scope | `mutate` set to changed **line ranges** (`src/x.ts:40-58`); `--all` mutates the root's source | mutants of the **functions overlapping changed lines** (mutmut works per function); `--all` → whole package |
| Config | Generated under `.codemate/`, passed to `stryker run <config>` | Generated under `.codemate/`. In the container: a copy of the repo, dependencies installed there from the repo's own manifest. |
| Output | JSON reporter (mutation-testing-report schema) | mutmut's per-mutant results |

**Batched parallel pipeline.** Its purpose is to **cut wall-clock time**: the reference is the
batched run that went from nearly an hour to under 3 minutes by calling `node --test` once instead
of once per mutant (§1, prior art).

1. **The test process starts once per batch, never once per mutant.** Stryker writes every mutant
   into the code at once (mutant schemata), so a live test process moves between mutants by
   changing the active mutant. Only mutants in module-level code (static mutants) need a reload.
   mutmut gets the same effect by forking from a loaded process. If the project builds before
   testing (`tsc` to `dist/`), each sandbox builds once.
2. **Batches follow the test map.** Uncovered lines are dropped first (they're `CM-COV`). The
   remaining changed ranges are grouped so that ranges covered by the same test files land in the
   same batch.
3. **Each batch runs only its covering test files.** Inside a batch, runners with per-test
   coverage narrow it further for each mutant.
4. **Batches run in parallel,** each in its own sandbox, splitting the CPU budget between them
   (`--jobs` and per-batch concurrency: defaults from CPU count, or the calibrated values, §6.2.1).
5. **Streaming:** each batch's findings are appended to `findings.jsonl` as soon as it finishes,
   so the agent starts on them while other batches run. A batch that crashes is reported as
   skipped without losing the others.
6. Other phases run alongside mutation (execution step 4).

**Suites that share state** (a real test database, fixed ports) can't run batches in parallel
safely: mutants would be killed or survive for the wrong reasons, with no error. Each batch gets
`CODEMATE_WORKER=<n>` so a project's test setup can isolate itself, and `[mutation] parallel = false`
in `codemate.toml` runs batches one at a time. Calibration (§6.2.1) also catches it: a parallel
setting whose results differ from the serial baseline is rejected.

**Engine-level noise filter.** Before anything becomes a finding, the engine drops mutants that
can't matter, as turnwell's `score.mjs` does: string-literal mutants inside CSS class or style
values (a configurable pattern; the default matches Tailwind-style class lists). They are counted
in the summary and listed by rule in the Dismissed appendix, never silently dropped.

**Browser code.** Mutants in code that runs inside Playwright pages need the active mutant passed
into each page, as turnwell's `browser-mutant.mjs` does. Codemate ships that preload; projects turn
it on with `[mutation] browser = true`.

**Finding `CM-MUT`:** **one finding per source line** with at least one **survived** mutant; every
surviving mutant on that line is listed in its evidence. High on changed lines, medium elsewhere.
Killed and timed-out mutants are not findings.

**Untested code is reported once, as coverage.** Mutants no test reaches (Stryker's *no
coverage*, mutmut's *no tests*) are not `CM-MUT`: they are attached as evidence to the `CM-COV`
finding for the same block ("7 mutants here would go undetected").

### 6.2.1 Calibration — Taguchi orthogonal array

`codemate calibrate` finds the fastest mutation settings for a repo in a few trial runs instead of
trying every combination. It uses a Taguchi **L9 orthogonal array**: 4 factors at 3 levels in 9
runs, instead of 81.

| Factor | Levels (starting point; the builder tunes them) |
|---|---|
| Parallel batches | 1 · cores/2 · cores |
| Concurrency inside each batch | 1 · 2 · 4 |
| Test selection | whole suite · the batch's covering test files · per-test coverage where the runner has it (otherwise covering files) |
| Batch grouping | by file · by covering test set · fixed size |

- Every trial runs the **same sample of mutants** (default ~60, drawn across the changed files).
  The response measured is wall-clock time.
- A serial, whole-suite run of the sample is the **baseline**. A trial whose killed/survived
  results differ from it is **rejected**: it's fast because it's wrong (shared state, missing tests).
- The main effect of each factor picks its best level, then one confirmation run checks the
  combination.
- The result is saved in `.codemate/calibration.json` and reused until the lockfile, the test
  config or `codemate.toml` changes. `review` uses it when present and defaults otherwise.
- **Out of scope:** switching on several mutants per test run, arranged by an orthogonal array.
  Mutants can mask each other, and Stryker switches on one mutant at a time.

### 6.3 Phase 2 — Relevant mutants (agent only)

For every `CM-MUT`, the agent decides:

- **relevant** — a real test gap. *Why* names the behaviour no test checks; *Fix* describes the
  missing test (inputs and the assertion).
- **noise** — equivalent mutant, logging/message text, unreachable or defensive code. Goes to the
  Dismissed appendix with the reason.

### 6.4 Phase 3 — Bad smells

| Rule | Tool | Default |
|---|---|---|
| `CM-DUP` duplicated code | `jscpd` (both languages, JSON reporter, run via `npx`) | min 50 tokens; medium |
| `CM-LONG` long function | `lizard` | NLOC > 50; low |
| `CM-PARAMS` too many parameters | `lizard` | > 5; low |
| `CM-SMELL-AI` design-level smell | **agent**, changed code only | feature envy, god class, shotgun surgery, primitive obsession, etc.; agent sets severity |

Semgrep was considered and is **out of v1**: its native Windows support is limited and it would
need a Codemate rule set written from scratch.

### 6.5 Phase 4 — Coverage and good practices

- **`CM-COV` uncovered changed lines:** computed by the engine from LCOV + diff hunks, one finding
  per contiguous uncovered block, with Stryker's no-coverage mutants for that block as evidence. Medium. (`--all`: per function below a configurable line-coverage
  threshold.)
- **`CM-LINT`:** the **project's own** linter and config — `eslint --format json` / `ruff check
  --output-format json` — on changed files. Linter error → medium, warning → low. No linter config
  in the project → no lint findings, noted in the report. Codemate ships no rules of its own.
- **`CM-CONV` conventions:** the agent reads the project's own convention docs (default list:
  `CLAUDE.md`, `AGENTS.md`, `CONTRIBUTING.md`, `docs/conventions/**`; configurable) and checks the
  changed code against them, quoting the rule broken. Medium.

"Good practices" therefore means **what the project itself has written down or configured**, not a
fixed list that ships with Codemate.

### 6.6 Phase 5 — N+1

**telemetry-checker** (`D:\Dev\telemetry-checker`, github.com/PedroBluhm/telemetry-checker) is the
detector. Today it runs in-process in Python (DB-API layer). The owner's plan is to **containerize
it between the app and a throwaway database**, language-agnostic, built in Python. That proxy mode
is telemetry-checker work, not Codemate work.

**Codemate's contract** is the same for both modes:

```toml
# <target>/codemate.toml
[nplusone]
command = "docker compose -f telemetry.compose.yml run --rm checker"   # or: telemetry-checker run --scenarios ... --format json --out ...
report  = ".codemate/telemetry.json"
```

- Codemate runs `command`, then reads `report` — telemetry-checker's JSON
  (`reporting/finding.py`: `scenarios[] → violations[]` with `type`, `count`, `fingerprint`,
  `sample_sql`, `callsites`).
- Not configured → phase skipped ("telemetry-checker not configured for this repo").
- **`CM-N1`** (measured, rule type `nplusone`): high. **`CM-QCOUNT`** (rule type `count`): medium.
- **Call-site gap:** a wire-level proxy sees SQL but not which line sent it. When `callsites` is
  empty, the agent finds the likely call-site by searching the changed code for the query's tables
  and ORM calls, and records it with `--location`, marked *inferred* in the report.
  (telemetry-checker could close this gap itself, e.g. by having apps tag SQL with comments — its
  own design question.)
- **`CM-N1-SUSPECT`:** separately, the agent reads changed code for query-in-a-loop patterns.
  Low severity, labelled *suspected, not measured*. This is the only N+1 signal TypeScript gets
  until the proxy mode exists.

---

## 7. Findings model

`run.json` (written by the engine; phase statuses updated as the run progresses):

```jsonc
{
  "id": "2026-12-08T22-41-05Z",
  "state": "running",                        // running | ended
  "mode": "changed",                         // "changed" | "all"
  "base_ref": "main", "base_sha": "…", "head_sha": "…", "dirty": true,
  "roots": [{ "path": "apps/api", "language": "typescript", "test_runner": "vitest" }],
  "phases": [{ "phase": 1, "root": "apps/api", "status": "ran",   // pending | running | ran | skipped | failed
               "reason": null, "tool": "stryker", "tool_version": "…", "duration_s": 212,
               "batches": { "total": 6, "done": 4 } }]
}
```

`findings.jsonl` (append-only — one finding per line; a written line is never changed):

```jsonc
{ "id": "CM-MUT-3f9a1c2e",                   // stable: hash(rule, file, anchor, rule-specific key)
  "phase": 1, "rule": "CM-MUT", "severity": "high", "language": "typescript",
  "location": { "file": "src/billing/invoice.ts", "start_line": 42, "end_line": 42, "function": "invoice" },
  "scope": "changed_lines",                  // changed_lines | changed_file | unchanged (--all)
  "title": "Surviving mutant: `total > 0` → `total >= 0`",
  "message": "…tool's own words…",
  "evidence": { "tool": "stryker", "raw_ref": "raw/stryker-batch-2.json", "details": { … } },
  "origin": "tool" }
```

`annotations.jsonl` (appended by `annotate` / `add-finding`):

```jsonc
{ "finding_id": "CM-MUT-3f9a1c2e", "verdict": "relevant", "why": "…", "fix": "…",
  "severity_override": null, "location_override": null, "author": "agent", "created_at": "…" }
```

Agent-originated findings are stored in `annotations.jsonl` as full finding records with
`origin: "agent"`. Later lines for the same `finding_id` replace earlier ones.

---

## 8. Report

`report.md` and `report.html` are rendered from the same data and templates (Jinja2).

**Layout:**

1. **Header** — repo, mode, base ref and SHAs, roots and languages, phases run / skipped (with reasons).
2. **Summary** — counts per phase × severity; worst files; how many findings the AI reviewed.
3. **One section per phase (0–5)**, entries ordered by scope (changed lines first), then severity,
   then file. In changed-files mode, a visible divider separates *on changed lines* from
   *elsewhere in changed files*.
4. **Dismissed** — findings the agent judged as noise, each with its reason.
5. **Skipped phases** — what didn't run and why.

**Entry format** (agreed with the owner):

```
### CM-MUT-3f9a1c2e · Surviving mutant · src/billing/invoice.ts:42   [high]
Phase 2 — relevant mutants
What:     `total > 0` → `total >= 0` survived
Why:      no test exercises a zero total; refunds hit this path
Evidence: Stryker mutant #314 — 12 covering tests, 0 killed it
Fix:      add a test asserting invoice(total=0) is rejected
```

*What* and *Evidence* come from the tools. *Why* and *Fix* come from the agent. In a tools-only
report, entries show *Not reviewed by AI* in place of *Why/Fix*. Agent-originated findings carry an
*AI finding* label; inferred locations carry *inferred*.

**HTML:** a single self-contained file — inline CSS, no network requests, no external assets —
so it can be opened locally or attached. Entries collapsible; light/dark readable.

---

## 9. The agent

**File:** `D:\Dev\agents-skills\agents\codemate.md`, same frontmatter shape as the existing
agents (`name`, `description`, `tools`, optional `model`).

- **Tools:** `Bash, Read, Grep, Glob`. No `Write`/`Edit` — the agent records everything through
  the CLI, and never edits the code it reviews.
- **Flow:**
  1. Start `codemate review --detach` with whatever the user asked for (`--all`, `--base`).
  2. **While the run is going:** loop `codemate findings --pending --wait 300 --min-severity medium`;
     for each finding, `codemate show <id>`, read more code only if needed, then `codemate annotate`.
     Each `--wait` call returns well inside Claude Code's 10-minute command limit.
  3. **Once the run has ended:** annotate what's left, including low severity.
  4. Over the changed code: design smells, convention checks, N+1 suspicion → `codemate add-finding`;
     locate N+1 call-sites the proxy couldn't → `codemate annotate --location`.
  5. `codemate render`, then reply with the summary counts and the paths to both reports.
- **Ordering and budget:** pending findings come ordered by scope, then severity. Low-severity
  findings wait until the run ends, so fast phases don't use up the budget before mutation results
  arrive. The agent annotates up to a configurable cap (default 150) and stops; the rest render as
  *Not reviewed by AI*, and the summary says how many.

---

## 10. Configuration

Optional `<target>/codemate.toml` (a TOML file at the root works for both TypeScript and Python
projects):

```toml
base = "main"
ignore = ["**/generated/**", "**/*.d.ts"]

[phases]
enabled = [0, 1, 2, 3, 4, 5]

[thresholds]
ccn_medium = 10
ccn_high = 20
nloc = 50
params = 5
duplication_min_tokens = 50

[tests]                       # per-root overrides, keyed by root path
"apps/api" = { command = "pnpm vitest run" }

[conventions]
paths = ["CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "docs/conventions/**"]

[agent]
max_annotations = 150

[nplusone]
command = "…"
report = "…"
```

Precedence: CLI flags > environment variables (`CODEMATE_*`) > `codemate.toml` > defaults —
the same order telemetry-checker uses.

---

## 11. Environment and packaging

- Engine installable with `pip`/`pipx` from GitHub, like telemetry-checker. `lizard` and `jinja2`
  are engine dependencies.
- **Tests and mutation run in the target's own environment** (its `node_modules`, its Python venv),
  because they must import the target's code.
- Tools that must live in that environment (Stryker core + runner plugin; `pytest-cov`, mutmut)
  are **used if the target already has them**. If not, Codemate provides them from a cache it owns
  (e.g. `~/.codemate/tools/`) **without touching the target's manifests or lockfiles**. The exact
  mechanism is the builder's, but it must be proven early (§13).
- `jscpd` runs via `npx` and needs nothing from the target. The linters are the target's own; if
  missing, `CM-LINT` is skipped for that root.
- Codemate's own `node:test` Stryker runner plugin and the Playwright preload ship with the engine
  and are wired in from its tool cache, never installed into the target.
- **Python mutation on Windows needs Docker** (or WSL). The engine builds and caches a Linux image
  per target with the target's dependencies installed from its own manifest.

---

## 12. Testing the engine

- **Unit:** every tool-output parser against recorded real outputs.
- **Fixture projects** under `tests/fixtures/`: TypeScript/Vitest, TypeScript/`node:test` (built
  with `tsc` to `dist/`, like turnwell), and Python/pytest, each with a small git history and seeded with known issues — one complex function, one
  surviving mutant, one duplicated block, one uncovered changed line, one lint violation. End-to-end
  tests run the real tools against them (marked slow).
- **Render:** golden-file tests for `report.md`; for `report.html`, check it is self-contained
  (no external URLs) and contains every finding.
- Built test-first, like telemetry-checker.
- **First real targets (assumed):** turnwell (npm, `tsc` to `dist/`, `node --test`, Playwright;
  its configs pass `--test-concurrency=1`, a sign of shared state) and telemetry-checker itself
  (Python, pytest, plain venv). pnpm workspaces and Poetry/uv environments are not proven in v1.

---

## 13. Risks — verify first

1. **Codemate's `node:test` runner plugin:** running a batch's test files repeatedly inside one
   long-lived process (node:test's programmatic `run()` without per-file process isolation) and
   switching the active mutant between runs. This is the core of the speed-up. Fallback: the
   `command` runner, labelled slow mode.
2. **mutmut 3 in a Linux container on Windows:** copying the target in, installing its
   dependencies from its own manifest, and mapping results back to host paths. Fallback: WSL.
3. **Stryker from a config under `.codemate/`** with plugins resolved without adding dependencies
   to the target (turnwell's `stryker-build.mjs` shows one trap: Stryker 9 builds before it links
   `node_modules`).
4. **Per-file coverage runs** for the test map may cost more than one suite run on large suites,
   and coverage of tests run from `dist/` must map back to source. Measure on the fixtures.
5. **A detached run on Windows** must keep running after the Bash call that started it returns,
   and `findings --wait` must see appended lines reliably while the engine is still writing.
6. **telemetry-checker's proxy mode** doesn't exist yet; Phase 5 for TypeScript is static-only
   until it does.

---

## 14. Left to the builder

- Module layout inside the engine; asyncio vs a process pool for running tools.
- JSON field names beyond those shown in §7.
- Batch-size heuristics and the default `--jobs`.
- HTML styling.
- The tool-provisioning mechanism in §11 (within its constraint).
- Whether stable IDs carry annotations over to a re-run of the same branch (nice to have).

---

## 15. Decisions

**Owner decided:**

- Report first: one entry per issue, Markdown and HTML. Fixing comes later.
- Changed files by default; whole codebase as an option.
- TypeScript and Python, both from the start.
- Codemate is a code repo plus an agent added to the AI suite as its interface.
- N+1 is telemetry-checker's job, containerized between the app and a throwaway DB,
  language-agnostic, built in Python.
- The phase plan (tools per phase, agent's role, "good practices" = the project's own config and docs).
- The mutation pipeline exists to **cut the run's length**. Reference: a batched Stryker run, nearly
  1 hour → under 3 minutes, calling `node --test` once rather than once per mutant.
- Taguchi orthogonal arrays are a concept to explore.

**Calls made while writing (owner to check):**

- Coverage runs before mutation, though the report keeps the owner's phase numbering.
- Besides the faster mutation run, findings stream into `findings.jsonl` as each phase and batch
  finishes, and the agent triages them while later batches run (`review --detach`, `findings --wait`).
- One `CM-MUT` per line with survived mutants. Untested code is reported once, as `CM-COV`, with
  no-coverage mutants as evidence; uncovered Python lines aren't mutated at all.
- No CI workflow, sharding or run merging in v1.
- Python mutation testing uses **mutmut 3**, in a Linux container on Windows. It loads the tests
  once and forks per mutant, the same property as the fast Stryker run. (An earlier draft picked
  Cosmic Ray to run natively on Windows, but it restarts the test command for every mutant.)
- Stryker runs with a runner that keeps the test process alive. Codemate writes its own for
  `node:test`; the `command` runner is a labelled slow-mode fallback.
- Batches are built from a **test map** (per-test-file coverage), and each runs only its covering
  tests.
- **Taguchi → `codemate calibrate`** in v1: an L9 array over batches, concurrency, test selection
  and grouping, with any result that differs from the serial baseline rejected. Several mutants per
  test run is out.
- Suites with shared state: `CODEMATE_WORKER` per batch, and `[mutation] parallel = false`.
- Engine drops cosmetic class-string mutants (counted and listed, not hidden). Playwright preload
  is opt-in.
- **Semgrep dropped from v1** (Windows support, and rules would need writing).
- No SARIF output in v1; Codemate has its own findings format.
- The agent has no write/edit tools; everything goes through the CLI.
- The agent stops after 150 annotations by default; the rest show *Not reviewed by AI*.
- `codemate.toml` at the target root for configuration.
- Exit code 0 regardless of findings (no gating in v1).
- Thresholds: CCN 10/20, NLOC 50, parameters 5, duplication 50 tokens.
