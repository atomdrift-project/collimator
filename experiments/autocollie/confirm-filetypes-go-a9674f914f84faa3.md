# Confirm FAIL — a9674f914f84faa3 on `filetypes/go`

Cycle `20261203T161434-confirm-a9674f914f84faa3` — 2026-12-03T16:14:34Z

averaged ensemble PR_AUC regressed: 0.9963 -> 0.9902 (tol 0.0050, K=3)

## Per-seed results (3 ran)

| | original | seed=47 | seed=48 | seed=49 | 
|---|---|---|---|---|
| key | `a9674f914f84faa3` | `2091a8ce11c08eb5` | `2091a8ce11c08eb5` | `2091a8ce11c08eb5` |
| PR AUC | 0.9963 | 0.9894 | 0.9981 | 0.9982 |
| ROC AUC | 0.9998 | 0.9997 | 0.9999 | 0.9999 |
| Recall@L50 | — | 0.0052 | 0.7686 | 0.7427 |
| verdict | — | FAIL | PASS | PASS |

## Disposition

This spec did not survive multi-seed reseeding (2/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
