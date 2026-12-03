# Confirm FAIL — ca187fbdc92f7079 on `filetypes/ooxml`

Cycle `20261202T235850-confirm-ca187fbdc92f7079` — 2026-12-02T23:58:50Z

confirmation measured L25 recall regressed: 0.97798 -> 0.97739

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `ca187fbdc92f7079` | `bdd675a9c44469ff` | `bdd675a9c44469ff` | `bdd675a9c44469ff` |
| PR AUC | 0.9998 | 0.9998 | 0.9998 | 1.0000 |
| ROC AUC | 0.9983 | 0.9979 | 0.9979 | 0.9997 |
| Recall@L50 | — | 0.7657 | 0.7545 | 0.9332 |
| verdict | — | PASS | PASS | PASS |

## Disposition

This spec did not survive multi-seed reseeding (3/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
