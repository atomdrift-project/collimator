# Confirm FAIL — 41f1a2a695b3a374 on `filetypes/csharp`

Cycle `20261213T202111-confirm-41f1a2a695b3a374` — 2026-12-13T20:21:11Z

confirmation recall at FPR 750 regressed: 0.71470 -> 0.66859

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `41f1a2a695b3a374` | `e81f56f8565bf2bc` | `e81f56f8565bf2bc` | `e81f56f8565bf2bc` |
| PR AUC | 0.9831 | 0.9795 | 0.9776 | 0.9808 |
| ROC AUC | 0.9997 | 0.9996 | 0.9996 | 0.9996 |
| Recall@L50 | — | 0.5735 | 0.6398 | 0.6715 |
| verdict | — | PASS | FAIL | PASS |

## Disposition

This spec did not survive multi-seed reseeding (2/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
