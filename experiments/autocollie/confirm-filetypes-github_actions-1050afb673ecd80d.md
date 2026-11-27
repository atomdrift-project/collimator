# Confirm FAIL — 1050afb673ecd80d on `filetypes/github_actions`

Cycle `20261125T062943-confirm-1050afb673ecd80d` — 2026-11-25T06:29:43Z

confirmation measured L25 recall regressed: 0.86667 -> 0.73333

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `1050afb673ecd80d` | `751d67ec5fa437ab` | `751d67ec5fa437ab` | `751d67ec5fa437ab` |
| PR AUC | 0.9194 | 0.9217 | 0.9335 | 0.9430 |
| ROC AUC | 0.9995 | 0.9994 | 0.9995 | 0.9995 |
| Recall@L50 | — | 0.7333 | 0.7333 | 0.8000 |
| verdict | — | PASS | PASS | PASS |

## Disposition

This spec did not survive multi-seed reseeding (3/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
