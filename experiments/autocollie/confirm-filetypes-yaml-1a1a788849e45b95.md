# Confirm FAIL — 1a1a788849e45b95 on `filetypes/yaml`

Cycle `20261126T135705-confirm-1a1a788849e45b95` — 2026-11-26T13:57:05Z

averaged ensemble PR_AUC regressed: 0.5728 -> 0.5378 (tol 0.0050, K=3)

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `1a1a788849e45b95` | `50963dbf9dbe2144` | `50963dbf9dbe2144` | `50963dbf9dbe2144` |
| PR AUC | 0.5728 | 0.5239 | 0.5188 | 0.5285 |
| ROC AUC | 0.8345 | 0.8312 | 0.8041 | 0.8401 |
| Recall@L50 | — | 0.1600 | 0.1600 | 0.1600 |
| verdict | — | FAIL | FAIL | FAIL |

## Disposition

This spec did not survive multi-seed reseeding (0/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
