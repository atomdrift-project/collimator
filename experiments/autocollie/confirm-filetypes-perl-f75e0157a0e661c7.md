# Confirm FAIL — f75e0157a0e661c7 on `filetypes/perl`

Cycle `20261202T234214-confirm-f75e0157a0e661c7` — 2026-12-02T23:42:14Z

confirmation measured L25 recall regressed: 0.83333 -> 0.77778

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `f75e0157a0e661c7` | `89fce905fc345e77` | `89fce905fc345e77` | `89fce905fc345e77` |
| PR AUC | 0.8929 | 0.8995 | 0.9023 | 0.8997 |
| ROC AUC | 0.9812 | 0.9947 | 0.9903 | 0.9938 |
| Recall@L50 | — | 0.7037 | 0.7407 | 0.6667 |
| verdict | — | PASS | PASS | PASS |

## Disposition

This spec did not survive multi-seed reseeding (3/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
