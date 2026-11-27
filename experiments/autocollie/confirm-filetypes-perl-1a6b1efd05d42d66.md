# Confirm FAIL — 1a6b1efd05d42d66 on `filetypes/perl`

Cycle `20261125T041537-confirm-1a6b1efd05d42d66` — 2026-11-25T04:15:37Z

confirmation measured L25 recall regressed: 0.81481 -> 0.79630

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `1a6b1efd05d42d66` | `f6a0ba8c5924f840` | `f6a0ba8c5924f840` | `f6a0ba8c5924f840` |
| PR AUC | 0.8864 | 0.8915 | 0.8986 | 0.8978 |
| ROC AUC | 0.9882 | 0.9904 | 0.9962 | 0.9946 |
| Recall@L50 | — | 0.7222 | 0.6852 | 0.7037 |
| verdict | — | PASS | PASS | PASS |

## Disposition

This spec did not survive multi-seed reseeding (3/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
