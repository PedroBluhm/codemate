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

All commands accept `--repo PATH` (default: current directory); any directory inside the repo works, as Codemate uses the git top level. Every command except `review` also accepts `--run ID` (default: `latest`). Usage and configuration errors, and a `--repo` that is not inside a git repository, print a message to stderr and exit with code 2.

### `codemate review`

```
codemate review [--repo PATH] [--base REF] [--all] [--phases 0,3,4] [--jobs N]
```

Creates a run, runs the enabled phases per project root in parallel, writes the report, and prints the absolute run directory as the last line.

- `--base REF`: diff against this ref (default: `base` from config, `main`).
- `--all`: review every file instead of only the changed ones.
- `--phases`: comma-separated phase numbers to run (default: all enabled).
- `--jobs N`: parallel workers, 1 or more (default: `jobs` from config, else the CPU count).

### `codemate findings`

```
codemate findings [--run ID] [--pending] [--min-severity high|medium|low]
```

One line per finding, sorted by scope (changed lines, changed file, unchanged), then severity, file and line:

```
<id>  <severity>  <scope>  <file>:<line>  <title>
```

Fields are separated by two spaces; the title is last. `--pending` lists only tool findings that have no annotation yet, capped by the annotation budget, and ends with one footer line: `# <n> pending shown, <m> more beyond the annotation budget`, `# <n> pending`, or `# annotation budget used up (<max>)`.

### `codemate show`

```
codemate show <id> [--run ID]
```

Prints the context bundle for one finding: a header `id  rule  severity  scope`, the title, `location: file:N[-M] (function)`, a numbered code excerpt (lines changed by the branch are marked with `> `), an `other location:` block with its own excerpt for `CM-DUP`, then `evidence:` followed by the tool evidence as indented JSON.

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

[mutation]                     # reserved for M2
parallel = true
browser = false

[nplusone]                     # reserved for M6
command = "..."
report = "..."
```

The defaults shown are the real defaults except where a line is an example (`ignore`, `jobs`, `[tests]`, `[nplusone]`).

Globs match the whole path, not a suffix: `ignore` patterns match repo-relative paths and `[tests] files` patterns match paths relative to the root, so write `**/` to match at any depth (`**/test_*.py`, not `test_*.py`).

## Runs

Each review writes to `<repo>/.codemate/runs/<id>/`, where `<id>` is a UTC timestamp such as `2026-12-08T14-30-00Z`. `<repo>/.codemate/runs/LATEST` names the newest run. `.codemate/` ignores itself (Codemate writes `.codemate/.gitignore` when it is missing), so runs never show up in `git status` or in a later review.

| File | Content |
|---|---|
| `run.json` | run metadata: mode, base and head SHAs, roots, per-phase status |
| `changes.json` | the change set the run was scoped to |
| `findings.jsonl` | findings from the tools |
| `annotations.jsonl` | the agent's annotations and the findings it added |
| `raw/` | raw tool output |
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

## Not in M1

- Mutation testing (phases 1 and 2, `CM-MUT`): reported as skipped, arrives in M2.
- N+1 detection (phase 5, `CM-N1`, `CM-QCOUNT`): reported as skipped, arrives in M6. `CM-N1-SUSPECT` is only an agent-written hint.
- `--detach` (running a review in the background).
