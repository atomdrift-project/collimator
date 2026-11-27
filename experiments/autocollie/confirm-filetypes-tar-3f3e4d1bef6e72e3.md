# Confirm FAIL — 3f3e4d1bef6e72e3 on `filetypes/tar`

Cycle `20261125T220100-confirm-3f3e4d1bef6e72e3` — 2026-11-25T22:01:00Z

confirmation tied L25 recall but lost zero-FP recall

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `3f3e4d1bef6e72e3` | `4de9d3d058ffd29e` | `4de9d3d058ffd29e` | `4de9d3d058ffd29e` |
| PR AUC | 0.9718 | 0.9721 | 0.9517 | 0.9706 |
| ROC AUC | 0.9914 | 0.9920 | 0.9862 | 0.9921 |
| Recall@L50 | — | 0.6783 | 0.6435 | 0.6261 |
| verdict | — | PASS | FAIL | PASS |

## Disposition

This spec did not survive multi-seed reseeding (2/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
