# Confirm FAIL — 61f094cab4ea660d on `filetypes/vbs`

Cycle `20261203T000900-confirm-61f094cab4ea660d` — 2026-12-03T00:09:00Z

confirmation measured L25 recall regressed: 0.97902 -> 0.95748

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `61f094cab4ea660d` | `e90abc96f14c4b5a` | `e90abc96f14c4b5a` | `e90abc96f14c4b5a` |
| PR AUC | 0.9999 | 0.9986 | 0.9998 | 0.9998 |
| ROC AUC | 0.9996 | 0.9964 | 0.9994 | 0.9995 |
| Recall@L50 | — | 0.4048 | 0.9337 | 0.9354 |
| verdict | — | PASS | PASS | PASS |

## Disposition

This spec did not survive multi-seed reseeding (3/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
