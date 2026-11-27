# Confirm FAIL — 1f2e6c0891f9d9af on `filetypes/crate`

Cycle `20261126T134510-confirm-1f2e6c0891f9d9af` — 2026-11-26T13:45:10Z

averaged ensemble PR_AUC regressed: 0.5526 -> 0.3767 (tol 0.0050, K=3)

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `1f2e6c0891f9d9af` | `b4c308e90962f2e8` | `b4c308e90962f2e8` | `b4c308e90962f2e8` |
| PR AUC | 0.5526 | 0.0732 | 0.1225 | 0.0596 |
| ROC AUC | 0.9887 | 0.7960 | 0.7915 | 0.7062 |
| Recall@L50 | — | 0.3077 | 0.5385 | 0.4615 |
| verdict | — | FAIL | FAIL | FAIL |

## Disposition

This spec did not survive multi-seed reseeding (0/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
