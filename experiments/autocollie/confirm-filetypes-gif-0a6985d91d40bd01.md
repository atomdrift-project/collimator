# Confirm FAIL — 0a6985d91d40bd01 on `filetypes/gif`

Cycle `20261125T073102-confirm-0a6985d91d40bd01` — 2026-11-25T07:31:02Z

averaged ensemble PR_AUC regressed: 0.9945 -> 0.9788 (tol 0.0050, K=3)

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `0a6985d91d40bd01` | `5bceae6688a21436` | `5bceae6688a21436` | `5bceae6688a21436` |
| PR AUC | 0.9945 | 0.9838 | 0.9897 | 0.9676 |
| ROC AUC | 0.9998 | 0.9993 | 0.9995 | 0.9984 |
| Recall@L50 | — | 0.8462 | 0.9231 | 0.8462 |
| verdict | — | FAIL | PASS | FAIL |

## Disposition

This spec did not survive multi-seed reseeding (1/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
