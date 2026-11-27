# Confirm FAIL — 9bad57d1d2c82f97 on `filetypes/applescript`

Cycle `20261125T154752-confirm-9bad57d1d2c82f97` — 2026-11-25T15:47:52Z

averaged ensemble PR_AUC regressed: 0.9406 -> 0.9255 (tol 0.0050, K=3)

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `9bad57d1d2c82f97` | `2b973167e3d2870e` | `2b973167e3d2870e` | `2b973167e3d2870e` |
| PR AUC | 0.9406 | 0.9255 | 0.9255 | 0.9255 |
| ROC AUC | 0.9929 | 0.9917 | 0.9917 | 0.9917 |
| Recall@L50 | — | 0.3636 | 0.3636 | 0.3636 |
| verdict | — | FAIL | FAIL | FAIL |

## Disposition

This spec did not survive multi-seed reseeding (0/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
