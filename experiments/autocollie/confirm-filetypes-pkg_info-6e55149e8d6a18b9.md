# Confirm FAIL — 6e55149e8d6a18b9 on `filetypes/pkg_info`

Cycle `20261126T191252-confirm-6e55149e8d6a18b9` — 2026-11-26T19:12:52Z

confirmation measured L25 recall regressed: 0.92021 -> 0.88298

## Per-seed results (3 ran)

| | original | seed=43 | seed=44 | seed=45 | 
|---|---|---|---|---|
| key | `6e55149e8d6a18b9` | `e5c6b09ea9c5c9fd` | `e5c6b09ea9c5c9fd` | `e5c6b09ea9c5c9fd` |
| PR AUC | 0.9903 | 0.9906 | 0.9876 | 0.9904 |
| ROC AUC | 0.9993 | 0.9993 | 0.9990 | 0.9993 |
| Recall@L50 | — | 0.7660 | 0.7606 | 0.7553 |
| verdict | — | PASS | PASS | PASS |

## Disposition

This spec did not survive multi-seed reseeding (3/3 held). Suggest abandoning the idea or letting the LLM propose a variant.
