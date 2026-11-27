# Confirm FAIL — 4b0fcfcf804a6054 on `filetypes/lnk`

Cycle `20261125T112601-confirm-4b0fcfcf804a6054` — 2026-11-25T11:26:01Z

confirmation measured L25 recall regressed: 0.93310 -> 0.86796

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `4b0fcfcf804a6054` | `75e83fa996e518ad` | `75e83fa996e518ad` | `75e83fa996e518ad` |
| PR AUC | 0.9984 | 0.9982 | 0.9974 | 0.9984 |
| ROC AUC | 0.9941 | 0.9934 | 0.9910 | 0.9941 |
| Recall@L50 | — | 0.7113 | 0.6180 | 0.8028 |
| verdict | — | PASS | PASS | PASS |

## Disposition

This spec did not survive multi-seed reseeding (3/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
