# Codemate review — repo

- **Run:** 2026-12-08T10-00-00Z
- **Mode:** changed
- **Base:** main (aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa)
- **Head:** bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
- **Roots:** . (python)

## Phases

| Phase | Root | Tool | Status | Reason |
|---|---|---|---|---|
| 0 — Cyclomatic complexity | . (python) | lizard | ran |  |
| 1 — Mutation testing | . | mutmut | skipped | mutation testing not configured |
| 3 — Bad smells | . (python) | jscpd | ran |  |
| 4 — Coverage and good practices | . (python) | coverage | ran | 1 of 2 test files failed; coverage is partial |
| 4 — Coverage and good practices | . (python) | ruff | ran |  |

## Summary

3 of 5 findings reviewed by AI. Dismissed as noise: 1.

| Phase | High | Medium | Low | Total |
|---|---|---|---|---|
| 0 — Cyclomatic complexity | 1 | 0 | 0 | 1 |
| 1 — Mutation testing | 0 | 0 | 0 | 0 |
| 2 — Relevant mutants | 0 | 0 | 0 | 0 |
| 3 — Bad smells | 1 | 1 | 0 | 2 |
| 4 — Coverage and good practices | 0 | 0 | 1 | 1 |
| 5 — N+1 queries | 0 | 0 | 0 | 0 |
| **Total** | 2 | 1 | 1 | 4 |

**Worst files**

1. `billing/rules.py` — weight 6 (2 findings)
2. `billing/tax.py` — weight 3 (2 findings)

## Phase 0 — Cyclomatic complexity

**On changed lines**

### CM-CPLX-3f9a1c2e · Cyclomatic complexity · `billing/rules.py:14` · **high** · *inferred*
*Phase 0 — Cyclomatic complexity*

- **What:** Cyclomatic complexity 14 in `classify`
- **Why:** Branches nest four levels deep.
- **Evidence:** lizard: CCN 14, 31 NLOC, 6 params
- **Fix:** Split by customer tier.

## Phase 1 — Mutation testing

Not run — see Skipped phases.

## Phase 2 — Relevant mutants

Not run — see Skipped phases.

## Phase 3 — Bad smells

**On changed lines**

### CM-SMELL-AI-dddd0004 · Design smell · `billing/rules.py:50` · **high** · *AI finding*
*Phase 3 — Bad smells*

- **What:** God function mixes tax and discounts
- **Why:** message for CM-SMELL-AI-dddd0004
- **Evidence:** AI finding
- **Fix:** No fix suggested

**Elsewhere in changed files**

### CM-DUP-aaaa0001 · Duplicated code · `billing/tax.py:40` · **medium**
*Phase 3 — Bad smells*

- **What:** Duplicated code (12 lines) with billing/vat.py:7
- **Why:** Not reviewed by AI
- **Evidence:** jscpd: 12 lines duplicated with billing/vat.py:7-18
- **Fix:** Not reviewed by AI

## Phase 4 — Coverage and good practices

**On changed lines**

### CM-LINT-cccc0003 · Lint · `billing/tax.py:3` · **low**
*Phase 4 — Coverage and good practices*

- **What:** ruff E501: line too long (x < y & z)
- **Why:** Not reviewed by AI
- **Evidence:** ruff E501
- **Fix:** Not reviewed by AI

## Phase 5 — N+1 queries

Not run — see Skipped phases.

## Dismissed as noise

- `CM-COV-bbbb0002` · Uncovered changed lines · `billing/rules.py:30` — Generated stub, never executed.

## Skipped phases

- Phase 1 — Mutation testing (mutmut, root .): skipped — mutation testing not configured
