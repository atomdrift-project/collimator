# Confirm FAIL — e40c6c5e81b67494 on `filetypes/go_module`

Cycle `20261205T083920-confirm-e40c6c5e81b67494` — 2026-12-05T08:39:20Z

confirmation measured L25 recall regressed: 0.62230 -> 0.57554

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `e40c6c5e81b67494` | `4f5732f895156104` | `4f5732f895156104` | `4f5732f895156104` |
| PR AUC | 0.9711 | 0.9710 | 0.9671 | 0.9642 |
| ROC AUC | 0.9965 | 0.9976 | 0.9972 | 0.9973 |
| Recall@L50 | — | 0.6079 | 0.2770 | 0.3597 |
| verdict | — | PASS | PASS | FAIL |

## Disposition

This spec did not survive multi-seed reseeding (2/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
