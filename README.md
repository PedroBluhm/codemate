# Codemate

Codemate is an AI-assisted code review engine. The `codemate` CLI scopes a review to the files and lines a branch changed, runs deterministic analysis tools (cyclomatic complexity, duplication, coverage, lint), and stores the results as findings in a run directory. The engine never calls an LLM. A coding agent (the `codemate` Claude Code agent) reads the findings through the CLI, judges each one, writes a Why and a Fix, adds findings the tools cannot detect (design smells, convention breaks), and renders a Markdown and an HTML report.

## Install

For development:

```
pip install -e ".[dev]"
```

For use:

```
pipx install git+https://github.com/PedroBluhm/codemate
```

Requires Python 3.11 or newer.

### External tools

- `git`, always.
- Node.js and `npx`. Duplication runs `npx --yes jscpd@4`, which downloads jscpd on first use (network access needed once).
- The target project's own linter: ESLint for JavaScript/TypeScript roots and ruff for Python roots. ESLint must already be installed in the target: Codemate runs `npx --no eslint` and never downloads it. ruff runs as `python -m ruff` with the root's interpreter, else as `ruff` from PATH. A root is linted only when a linter config exists in its directory or a parent directory up to the repo top (`eslint.config.*`, `.eslintrc*` or `eslintConfig` in `package.json`; `ruff.toml`, `.ruff.toml` or `[tool.ruff]` in `pyproject.toml`); otherwise lint is skipped with that reason.
- The target project's own test runner and coverage provider: `@vitest/coverage-v8` for Vitest projects, `pytest-cov` for pytest projects. For Python targets, `[tests."<root>"].python` in `codemate.toml` selects the interpreter that has them.

A phase whose tool is missing is recorded as failed or skipped in the run; the other phases still run.

## Commands

| Command | Purpose |
|---|---|
| `review` | create a run and run the phases; `--detach` runs the engine in the background |
| `status` | the run's state and one line per phase |
| `findings` | list findings; `--pending --wait SECONDS` waits for pending ones while a run is going |
| `show` | the context bundle for one finding |
| `annotate`, `add-finding` | record the agent's verdicts and findings |
| `render` | re-render the report |

All commands accept `--repo PATH` (default: current directory); any directory inside the repo works, as Codemate uses the git top level. Every command except `review` also accepts `--run ID` (default: `latest`). Usage and configuration errors, and a `--repo` that is not inside a git repository, print a message to stderr and exit with code 2.

### `codemate review`

```
codemate review [--repo PATH] [--base REF] [--all] [--phases 0,3,4] [--jobs N] [--detach]
```

Creates a run, runs the enabled phases per project root in parallel, writes the report, and prints the absolute run directory as the last line.

- `--base REF`: diff against this ref (default: `base` from config, `main`).
- `--all`: review every file instead of only the changed ones.
- `--phases`: comma-separated phase numbers to run (default: all enabled).
- `--jobs N`: parallel workers, 1 or more (default: `jobs` from config, else the CPU count).
- `--detach`: start the engine in the background and return at once, printing the run directory as the last line. Follow the run with `codemate status` and `codemate findings --pending --wait`. Exit code 1 if the background engine could not start; the run is then ended with the reason.

### `codemate status`

```
codemate status [--repo PATH] [--run ID]
```

The first line is `run <id>  <running|ended|stopped>`. Then one line per phase: `<phase>  <root label>  <tool>  <status>`, followed by `batches <done>/<total>[, <failed> failed]` for mutation phases and a reason when the phase was skipped or failed. A run is `stopped` when it is still marked running but its heartbeat is more than 30 s old (the engine died); `engine.log` in the run directory says why.

### `codemate findings`

```
codemate findings [--run ID] [--pending] [--min-severity high|medium|low] [--wait SECONDS]
```

One line per finding, sorted by scope (changed lines, changed file, unchanged), then severity, file and line:

```
<id>  <severity>  <scope>  <file>:<line>  <title>
```

Fields are separated by two spaces; the title is last. `--pending` lists only tool findings that have no annotation yet, capped by the annotation budget, and ends with one footer line: `# <n> pending shown, <m> more beyond the annotation budget`, `# <n> pending`, or `# annotation budget used up (<max>)`.

`--wait SECONDS` needs `--pending` and is clamped to 0-540. It returns as soon as pending findings exist, the budget is used up, or the run is no longer running. After the usual footer it adds `# run still going` while the run is running, or `# run stopped before it ended; see codemate status` when it is stopped; it adds nothing once the run has ended.

### `codemate show`

```
codemate show <id> [--run ID]
```

Prints the context bundle for one finding: a header `id  rule  severity  scope`, the title, `location: file:N[-M] (function)`, a numbered code excerpt (lines changed by the branch are marked with `> `), an `other location:` block with its own excerpt for `CM-DUP`, then, for `CM-MUT` and for a `CM-COV` that carries mutants, a `mutants:` block, then `evidence:` followed by the tool evidence as indented JSON. A mutant entry looks like:

```
mutants:
  #8 LogicalOperator at 14:7, covered by 1 test
      - kind === "wholesale" && total > 1000
      + kind === "wholesale" || total > 1000
      tests: billing > classifies retail and wholesale
```

### `codemate annotate`

```
codemate annotate <id> --verdict relevant|noise --why TEXT [--fix TEXT]
                  [--severity high|medium|low] [--location FILE:LINE] [--run ID]
```

Records a verdict on a finding. `--fix` is required when the verdict is `relevant`. `--severity` overrides the severity; `--location` overrides where the finding is reported. Noise findings appear under Dismissed in the report with their reason.

### `codemate add-finding`

```
codemate add-finding --rule CM-SMELL-AI|CM-CONV|CM-N1-SUSPECT --file FILE --line N
                     [--end-line N] --title TEXT --why TEXT --fix TEXT
                     [--severity high|medium|low] [--run ID]
```

Adds a finding the agent found by reading code, already annotated as relevant, and prints its id. The id is derived from the rule, file, line and title, so repeating an identical call replaces the earlier finding rather than adding a second one. The file must exist in the repo, `--line` and `--end-line` must be 1 or greater, and whitespace and line breaks in `--title` collapse to single spaces.

### `codemate render`

```
codemate render [--run ID]
```

Re-renders the report from the run and prints the Markdown path, then the HTML path.

## Configuration

Optional `codemate.toml` at the repo root. Precedence: defaults, then file, then environment, then CLI flags. Unknown keys are an error.

```toml
base = "main"                  # diff base; env CODEMATE_BASE
ignore = ["vendor/**"]         # globs excluded from review
jobs = 4                       # parallel workers; env CODEMATE_JOBS

[phases]
enabled = [0, 3, 4]            # default: [0, 1, 2, 3, 4, 5]

[thresholds]                   # env CODEMATE_THRESHOLDS_<KEY>
ccn_medium = 10                # complexity above this is medium
ccn_high = 20                  # complexity above this is high
nloc = 50                      # CM-LONG: function length
params = 5                     # CM-PARAMS: parameter count
duplication_min_tokens = 50    # CM-DUP: minimum duplicated tokens
function_coverage = 80         # CM-COV: minimum function coverage, percent

[conventions]
paths = ["CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md", "docs/conventions/**"]

[agent]
max_annotations = 150          # annotation budget; env CODEMATE_AGENT_MAX_ANNOTATIONS

[tests."apps/api"]             # per project root ("." style roots normalize to the repo root)
command = "pytest"             # test command override
build = "npm run build"        # build step before tests
files = ["tests/unit/**/test_*.py"]  # restrict which test files run
python = "C:/path/to/python"   # interpreter with pytest-cov

[tests."apps/web:typescript"]  # a key may be "<path>:<language>" when a root holds two languages
command = "npx vitest run"

[mutation]
parallel = true                # false: one batch at a time, Stryker concurrency 1
browser = false
class_string_pattern = "..."   # see Mutation testing; "" disables the filter

[nplusone]                     # reserved for M6
command = "..."
report = "..."
```

The defaults shown are the real defaults except where a line is an example (`ignore`, `jobs`, `[tests]`, `class_string_pattern`, `[nplusone]`).

Globs match the whole path, not a suffix: `ignore` patterns match repo-relative paths and `[tests] files` patterns match paths relative to the root, so write `**/` to match at any depth (`**/test_*.py`, not `test_*.py`).

## Mutation testing

Phases 1 and 2 mutate the lines a branch changed and report the mutants no test kills (`CM-MUT`). It runs for Vitest and Jest roots with Stryker 10.1.1, which needs Node 22 or newer: with an older `node --version`, or no `node` on PATH, the root's mutation phase is skipped with that reason.

- **Which Stryker.** Codemate uses the target's own Stryker when it is version 10.x and its runner package (`@stryker-mutator/vitest-runner` or `@stryker-mutator/jest-runner`) is installed. Otherwise it installs its own copy (about 53 MB, once per repo) into `<repo>/.codemate/tools/stryker-10.1.1-<runner>/`. That directory is a cache: it is kept between runs, git-ignored with the rest of `.codemate/`, and safe to delete.
- **Sandboxes.** Each batch runs in a sandbox under the system temp dir, `codemate/<run id>-<hash>/...`, removed after the batch. The repo is never modified.
- **Batches.** Lines the coverage run reports as uncovered are never mutated (they are `CM-COV`); they cut the changed lines (with `--all`, every line of each covered file) into runs. A line coverage has no entry for, such as a closing `}` or a comment, stays inside its run, so a mutant spanning several lines is tested; a run needs at least one covered line. Runs are grouped by the test files that cover them; each batch mutates its runs and runs only those test files. Jest coverage runs `jest --runTestsByPath <file>` so the map is per file.
- **Parallelism.** Batches run in parallel under the one `--jobs` budget. `[mutation] parallel = false` runs one batch at a time with Stryker concurrency 1.
- **`class_string_pattern`.** Mutants that only change a class-name string (for example Tailwind utilities) are dropped by the engine and listed as "Dismissed by the engine" in the report. The default pattern matches Tailwind-prefixed class strings; set `""` to disable the filter.
- **`CODEMATE_WORKER`.** Every coverage test process and every Stryker batch gets `CODEMATE_WORKER=<n>` in its environment, unique among what runs at that moment; use it to pick a port or database name. Inside one batch with Stryker concurrency above 1, Stryker's own test-runner processes share the batch's number; a project that needs per-process isolation should combine it with Stryker's per-worker variable, `STRYKER_MUTATOR_WORKER`.

Findings: `CM-MUT` (phase 1, one per line with surviving mutants; high on changed lines, medium elsewhere) and a partial-coverage `CM-COV` titled "Line N: a mutant no test reaches" / "Line N: k mutants no test reaches" (phase 4). The agent judges them: a mutant judged relevant moves to "Phase 2 - Relevant mutants" in the report; noise goes to Dismissed.

Limitations:

- `node:test` roots are not mutated yet (M3); Python mutation is M4.
- A root whose vitest is not installed at the repo top cannot use Codemate's own Stryker; add Stryker 10 to that root's devDependencies.
- A root in a subdirectory whose dependencies are hoisted to the repo-top `node_modules` cannot resolve them from the temp-dir sandbox yet: when its test runner (`vitest` or `jest`) is not in its own `node_modules`, its mutation phase is skipped up front.
- Stryker matches the files to mutate as globs under the root's absolute path. Codemate escapes each file's path inside the root, but a root whose absolute path holds a glob character such as `[`, `{` or `*` gets no mutants.
- Vitest's coverage run filters test files by substring, so two test files whose paths end the same way (`test/a.test.ts` and `legacy/test/a.test.ts`) can mix their coverage.

## Runs

Each review writes to `<repo>/.codemate/runs/<id>/`, where `<id>` is a UTC timestamp such as `2026-12-08T14-30-00Z`. `<repo>/.codemate/runs/LATEST` names the newest run. `.codemate/` ignores itself (Codemate writes `.codemate/.gitignore` when it is missing), so runs never show up in `git status` or in a later review.

| File | Content |
|---|---|
| `run.json` | run metadata: mode, base and head SHAs, roots, per-phase status |
| `changes.json` | the change set the run was scoped to |
| `findings.jsonl` | findings from the tools |
| `annotations.jsonl` | the agent's annotations and the findings it added |
| `raw/` | raw tool output |
| `engine.log` | the background engine's output (with `--detach`) |
| `report.md`, `report.html` | the rendered report |

## Rules

| Rule | Phase | Source |
|---|---|---|
| `CM-CPLX` | 0 | Lizard complexity |
| `CM-LONG`, `CM-PARAMS` | 3 | Lizard length and parameter count |
| `CM-DUP` | 3 | jscpd duplication |
| `CM-SMELL-AI` | 3 | agent (`add-finding`) |
| `CM-COV` | 4 | coverage of changed lines and functions |
| `CM-LINT` | 4 | the project's own linter: ESLint (JavaScript/TypeScript) or ruff (Python) |
| `CM-CONV` | 4 | agent (`add-finding`) |
| `CM-N1-SUSPECT` | 5 | agent (`add-finding`) |

## Not yet

- Mutation of `node:test` roots (M3) and of Python (M4).
- N+1 detection (phase 5, `CM-N1`, `CM-QCOUNT`): reported as skipped, arrives in M6. `CM-N1-SUSPECT` is only an agent-written hint.
